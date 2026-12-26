#ifndef PSNATIVE_PSNATIVE_H
#define PSNATIVE_PSNATIVE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PSNATIVE_ENGINE_ABI 1u
#define PSNATIVE_SPU_COUNT 6u
#define PSNATIVE_SPU_LOCAL_STORE_SIZE (256u * 1024u)

typedef struct psnative_proof_result {
    uint32_t abi;
    uint32_t ppu_checksum;
    uint32_t spu_checksum;
    uint32_t dma_bytes;
    uint32_t mailbox_value;
    int32_t status;
} psnative_proof_result;

/* Big-endian guest-memory helpers. PS3 guest data is big-endian even though
 * the iPhone host is little-endian, so every guest load/store must be explicit.
 * Contract: memory must be non-NULL and offset+width in bounds; these are
 * hot-path helpers with no error channel, so violations are caller bugs. */
uint16_t psnative_load_be16(const uint8_t *memory, size_t offset);
uint32_t psnative_load_be32(const uint8_t *memory, size_t offset);
uint64_t psnative_load_be64(const uint8_t *memory, size_t offset);
void psnative_store_be16(uint8_t *memory, size_t offset, uint16_t value);
void psnative_store_be32(uint8_t *memory, size_t offset, uint32_t value);
void psnative_store_be64(uint8_t *memory, size_t offset, uint64_t value);

/* Phase 0 synthetic proof: exercises PPU-style register arithmetic, an SPU
 * local-store DMA copy, mailbox transfer, and big-endian memory access.
 * Returns 0 on success and fills result when non-NULL. */
int psnative_run_synthetic_proof(psnative_proof_result *result);

/* Swift-friendly entry point returning 0 on success or a failure bitmask. */
int psnative_synthetic_proof_status(void);

#ifdef __cplusplus
}
#endif

#endif
