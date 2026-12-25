#include "psnative/psnative.h"

#include <stdio.h>
#include <string.h>

#define CHECK(condition) do { if (!(condition)) { fprintf(stderr, "CHECK failed: %s:%d: %s\n", __FILE__, __LINE__, #condition); return 1; } } while (0)

int main(void) {
    uint8_t memory[16] = {0};
    psnative_store_be16(memory, 0, 0x1234);
    psnative_store_be32(memory, 2, 0x89abcdefu);
    psnative_store_be64(memory, 6, 0x0123456789abcdefULL);

    CHECK(memory[0] == 0x12 && memory[1] == 0x34);
    CHECK(psnative_load_be16(memory, 0) == 0x1234);
    CHECK(psnative_load_be32(memory, 2) == 0x89abcdefu);
    CHECK(psnative_load_be64(memory, 6) == 0x0123456789abcdefULL);

    psnative_proof_result first = {0};
    psnative_proof_result second = {0};
    int first_status = psnative_run_synthetic_proof(&first);
    int second_status = psnative_run_synthetic_proof(&second);
    CHECK(first_status == 0);
    CHECK(second_status == 0);
    CHECK(first.abi == PSNATIVE_ENGINE_ABI);
    CHECK(first.dma_bytes == 16u * 1024u);
    CHECK(first.ppu_checksum == second.ppu_checksum);
    CHECK(first.spu_checksum == second.spu_checksum);
    CHECK(first.mailbox_value == second.mailbox_value);
    int swift_entry_status = psnative_synthetic_proof_status();
    CHECK(swift_entry_status == 0);

    printf("PSNative synthetic proof PASS abi=%u ppu=%08x spu=%08x mailbox=%08x\n",
           first.abi, first.ppu_checksum, first.spu_checksum, first.mailbox_value);
    return 0;
}
