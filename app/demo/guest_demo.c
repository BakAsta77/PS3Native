/* PS3Native guest demo: proves clang+lld -> arm64 iOS guest.dylib on
   Windows/Linux with no Apple SDK. Real guest code is lifted PPU/SPU. */
extern void *malloc(unsigned long);
void *ps3native_guest_alloc(unsigned long n) { return malloc(n); }
int ps3native_guest_add(int a, int b) {
    /* Unsigned wraparound: signed overflow is UB for extreme inputs. */
    return (int)((unsigned int)a + (unsigned int)b);
}
const char *ps3native_guest_name(void) { return "PS3Native guest demo"; }
int ps3native_guest_entry(void) { return 42; }
