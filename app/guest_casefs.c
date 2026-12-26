/* See guest_casefs.h.  Component-wise case-insensitive resolution
 * with a small resolved-path cache (guest threads open the same
 * archives repeatedly; a directory scan per open of USRDIR is fine,
 * per streaming chunk it would not be). */
#include "guest_casefs.h"
#include <dirent.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>

#define CASEFS_CACHE 128
#define CASEFS_PATH_MAX 1024
static char g_cache_from[CASEFS_CACHE][CASEFS_PATH_MAX];
static char g_cache_to[CASEFS_CACHE][CASEFS_PATH_MAX];
static int g_cache_next;
static pthread_mutex_t g_cache_lock = PTHREAD_MUTEX_INITIALIZER;

static int path_exists(const char* p) {
    struct stat st;
    return stat(p, &st) == 0;
}

/* Find `name` inside directory `dir`, exact match first, then
 * case-insensitive.  Writes the on-disk name to out. 1 = found. */
static int lookup_component(const char* dir, const char* name,
                            char* out, size_t cap) {
    char candidate[CASEFS_PATH_MAX];
    int n = snprintf(candidate, sizeof candidate, "%s/%s", dir, name);
    if (n >= 0 && n < (int)sizeof candidate && path_exists(candidate)) {
        if (snprintf(out, cap, "%s", name) >= (int)cap) return 0;
        return 1;
    }
    DIR* d = opendir(dir[0] ? dir : ".");
    if (!d) return 0;
    int found = 0;
    struct dirent* e;
    while ((e = readdir(d)) != NULL) {
        if (strcasecmp(e->d_name, name) == 0 &&
            strlen(e->d_name) < cap) {
            /* Deterministic when several entries differ only by
             * case: lexicographically smallest, not readdir order. */
            if (!found || strcmp(e->d_name, out) < 0)
                snprintf(out, cap, "%s", e->d_name);
            found = 1;
        }
    }
    closedir(d);
    return found;
}

int ps3native_case_resolve(char* path, size_t cap) {
    if (!path || !*path || cap == 0) return 0;
    /* Never silently truncate: a path that cannot fit the cache
     * buffers or the caller's buffer is left exactly as given. */
    if (strlen(path) >= CASEFS_PATH_MAX || strlen(path) >= cap)
        return 0;
    if (path_exists(path)) return 0;   /* exact: nothing to do */

    /* Cache only absolute paths: a relative path can resolve
     * differently after a chdir, and the cache key would lie. */
    int cacheable = path[0] == '/';
    pthread_mutex_lock(&g_cache_lock);
    for (int i = 0; cacheable && i < CASEFS_CACHE; i++) {
        if (g_cache_from[i][0] && strcmp(g_cache_from[i], path) == 0) {
            if (!path_exists(g_cache_to[i])) {
                /* Stale entry (file moved/re-cased): drop it and
                 * re-resolve from disk below. */
                g_cache_from[i][0] = 0;
                break;
            }
            int changed = strcmp(g_cache_to[i], path) != 0;
            if (strlen(g_cache_to[i]) >= cap) {
                pthread_mutex_unlock(&g_cache_lock);
                return 0;
            }
            snprintf(path, cap, "%s", g_cache_to[i]);
            pthread_mutex_unlock(&g_cache_lock);
            return changed;
        }
    }
    pthread_mutex_unlock(&g_cache_lock);

    char original[CASEFS_PATH_MAX];
    snprintf(original, sizeof original, "%s", path);

    /* Walk components.  `built` is the resolved prefix so far. */
    char built[CASEFS_PATH_MAX] = "";
    const char* p = path;
    if (*p == '/') { snprintf(built, sizeof built, "/"); p++; }
    int ok = 1;
    while (*p) {
        const char* slash = strchr(p, '/');
        size_t len = slash ? (size_t)(slash - p) : strlen(p);
        if (len == 0) { p++; continue; }            /* double slash */
        char comp[512];
        if (len >= sizeof comp) { ok = 0; break; }
        memcpy(comp, p, len);
        comp[len] = 0;
        int last = (slash == NULL || slash[1] == 0);
        char real[512];
        const char* dir = built[0] ? built : ".";
        if (strcmp(comp, ".") == 0 || strcmp(comp, "..") == 0) {
            snprintf(real, sizeof real, "%s", comp);
        } else if (lookup_component(dir, comp, real, sizeof real)) {
            /* resolved (maybe different casing) */
        } else if (last) {
            /* Final component missing: creation path (O_CREAT/mkdir).
             * Keep the guest's name under the resolved parent. */
            snprintf(real, sizeof real, "%s", comp);
        } else {
            ok = 0;   /* intermediate dir truly absent */
            break;
        }
        size_t bl = strlen(built);
        size_t need = bl + (bl && built[bl - 1] != '/' ? 1 : 0)
                      + strlen(real) + 1;
        if (need > sizeof built) { ok = 0; break; }
        if (bl && built[bl - 1] != '/')
            strncat(built, "/", sizeof built - bl - 1);
        strncat(built, real, sizeof built - strlen(built) - 1);
        if (!slash) break;
        p = slash + 1;
    }
    if (!ok || !built[0] || strlen(built) >= cap) return 0;

    int changed = strcmp(built, original) != 0;
    if (changed)
        fprintf(stderr, "[casefs] '%s' -> '%s'\n", original, built);
    snprintf(path, cap, "%s", built);

    if (!cacheable) return changed;
    pthread_mutex_lock(&g_cache_lock);
    int slot = g_cache_next;
    g_cache_next = (g_cache_next + 1) % CASEFS_CACHE;
    snprintf(g_cache_from[slot], CASEFS_PATH_MAX, "%s", original);
    snprintf(g_cache_to[slot], CASEFS_PATH_MAX, "%s", built);
    pthread_mutex_unlock(&g_cache_lock);
    return changed;
}
