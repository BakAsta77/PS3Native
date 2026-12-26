"""Cooperative build cancellation with subprocess-tree kill.

One CancelToken per build. Every long subprocess (clang chunks,
node decryptor, ps3recomp python lifters, lld) is started through
token.run() / registered with the token, so Cancel can kill the
whole tree immediately instead of waiting for a chunk to finish:
Windows `taskkill /T /F`, POSIX process-group SIGTERM -> SIGKILL.
Pipeline stages also check the token between stages/chunks.
Cached objects and work files are never deleted, so a cancelled
build resumes where it stopped.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


class BuildCancelled(RuntimeError):
    """User pressed Cancel; work/cache preserved for resume."""


def kill_process_tree(proc: subprocess.Popen, force: bool = False) -> None:
    """Kill proc and its children. force=True skips the polite step."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, creationflags=_NO_WINDOW, timeout=10)
            if proc.poll() is None:
                proc.kill()
        else:
            # Only signal the group when proc leads its own session
            # (token.popen guarantees that).  A proc registered from
            # outside may share OUR process group; killpg there
            # would kill the builder app itself.
            pgid = os.getpgid(proc.pid)
            if pgid == proc.pid and pgid != os.getpgrp():
                os.killpg(pgid,
                          signal.SIGKILL if force else signal.SIGTERM)
            elif force:
                proc.kill()
            else:
                proc.terminate()
    except (ProcessLookupError, PermissionError, OSError,
            subprocess.TimeoutExpired):
        try:
            proc.kill()
        except Exception:
            pass


class CancelToken:
    """Thread-safe cancel flag + registry of running subprocesses."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self.cancelled:
            raise BuildCancelled("build cancelled by user")

    def cancel(self) -> None:
        """Set the flag and kill every registered subprocess tree."""
        self._event.set()
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            kill_process_tree(proc)

    def kill(self, proc, force: bool = False) -> None:
        kill_process_tree(proc, force=force)

    def register(self, proc: subprocess.Popen) -> subprocess.Popen:
        with self._lock:
            self._procs.add(proc)
        if self.cancelled:  # started racing the Cancel click
            kill_process_tree(proc)
        return proc

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    def popen(self, argv, **kwargs) -> subprocess.Popen:
        """Popen in its own process group/session, registered."""
        self.check()
        if kwargs.get("shell"):
            raise ValueError("CancelToken.popen: shell=True unsupported")
        if kwargs.get("text") or kwargs.get("universal_newlines"):
            kwargs.setdefault("encoding", "utf-8")
            kwargs.setdefault("errors", "replace")
        if os.name == "nt":
            # Merge, never let a caller drop the new-group flag the
            # tree kill relies on.
            kwargs["creationflags"] = (
                kwargs.get("creationflags", 0) | _NO_WINDOW | _NEW_GROUP)
        else:
            kwargs["start_new_session"] = True
        return self.register(subprocess.Popen(argv, **kwargs))

    def run(self, argv, capture_output: bool = True,
            text: bool = True, encoding: str = "utf-8",
            errors: str = "replace") -> subprocess.CompletedProcess:
        """subprocess.run equivalent that dies promptly on cancel.

        Raises BuildCancelled instead of returning when cancelled.
        """
        proc = self.popen(
            argv,
            stdout=subprocess.PIPE if capture_output else None,
            stderr=subprocess.PIPE if capture_output else None,
            text=text, encoding=encoding if text else None,
            errors=errors if text else None)
        cancelled_at = None
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if self.cancelled:
                        if cancelled_at is None:
                            cancelled_at = time.monotonic()
                            kill_process_tree(proc)
                        elif time.monotonic() - cancelled_at > 1.0:
                            kill_process_tree(proc, force=True)
                        if time.monotonic() - cancelled_at > 3.0:
                            # Proc dead but a grandchild that escaped
                            # the group still holds the pipes:
                            # communicate() would block forever.
                            # Abandon the pipes and report cancel.
                            raise BuildCancelled(
                                "build cancelled by user")
            if self.cancelled:
                raise BuildCancelled("build cancelled by user")
            return subprocess.CompletedProcess(argv, proc.returncode,
                                               out, err)
        finally:
            self.unregister(proc)
