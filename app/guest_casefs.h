/* PS3Native case-insensitive guest path resolution.
 *
 * PS3 disc filesystems (ISO9660/UDF as extracted) carry uppercase
 * names (D00.BIN, *.PAST), while titles routinely open them in
 * lowercase (d00.bin).  That worked on the PS3 and on Windows/macOS
 * default volumes; iOS APFS in the app container is case-sensitive,
 * so the open fails ENOENT and the title sits on a clear-black
 * frame with draws=0.  ps3native_case_resolve() rewrites a host
 * path in place to the on-disk casing, component by component.
 * Returns 1 when the path was rewritten, 0 when left unchanged
 * (already exact, or no case-insensitive match exists). */
#ifndef PS3NATIVE_GUEST_CASEFS_H
#define PS3NATIVE_GUEST_CASEFS_H
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
int ps3native_case_resolve(char* path, size_t cap);
#ifdef __cplusplus
}
#endif
#endif
