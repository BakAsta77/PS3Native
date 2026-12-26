/* PS3Native stub: CoreFoundation subset (locale language query).
 * CF symbols live in the CoreFoundation framework, not libSystem;
 * the guest resolves them by flat-namespace lookup at dlopen, which
 * works because the shell process (UIKit/SwiftUI) already loads CF. */
#pragma once
#include <stdint.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef const void *CFTypeRef;
typedef const struct __CFArray *CFArrayRef;
typedef const struct __CFString *CFStringRef;
typedef long CFIndex;
typedef unsigned char Boolean;
typedef uint32_t CFStringEncoding;
#define kCFStringEncodingUTF8 0x08000100u
CFArrayRef CFLocaleCopyPreferredLanguages(void);
CFIndex CFArrayGetCount(CFArrayRef);
const void *CFArrayGetValueAtIndex(CFArrayRef, CFIndex);
Boolean CFStringGetCString(CFStringRef, char *, CFIndex, CFStringEncoding);
void CFRelease(CFTypeRef);
#ifdef __cplusplus
}
#endif
