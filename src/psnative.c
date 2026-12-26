#include "psnative/psnative.h"

#include <stdlib.h>
#include <string.h>

uint16_t psnative_load_be16(const uint8_t *memory, size_t offset) {
    return (uint16_t)(((uint16_t)memory[offset] << 8) | memory[offset + 1]);
}

uint32_t psnative_load_be32(const uint8_t *memory, size_t offset) {
    return ((uint32_t)memory[offset] << 24) |
           ((uint32_t)memory[offset + 1] << 16) |
           ((uint32_t)memory[offset + 2] << 8) |
           (uint32_t)memory[offset + 3];
}

uint64_t psnative_load_be64(const uint8_t *memory, size_t offset) {
    return ((uint64_t)psnative_load_be32(memory, offset) << 32) |
           (uint64_t)psnative_load_be32(memory, offset + 4);
}

void psnative_store_be16(uint8_t *memory, size_t offset, uint16_t value) {
    memory[offset] = (uint8_t)(value >> 8);
    memory[offset + 1] = (uint8_t)value;
}

void psnative_store_be32(uint8_t *memory, size_t offset, uint32_t value) {
    memory[offset] = (uint8_t)(value >> 24);
    memory[offset + 1] = (uint8_t)(value >> 16);
    memory[offset + 2] = (uint8_t)(value >> 8);
    memory[offset + 3] = (uint8_t)value;
}

void psnative_store_be64(uint8_t *memory, size_t offset, uint64_t value) {
    psnative_store_be32(memory, offset, (uint32_t)(value >> 32));
    psnative_store_be32(memory, offset + 4, (uint32_t)value);
}

static uint32_t checksum_words(const uint8_t *memory, size_t bytes) {
    uint32_t checksum = 2166136261u;
    for (size_t offset = 0; bytes - offset >= 4; offset += 4) {
        checksum ^= psnative_load_be32(memory, offset);
        checksum *= 16777619u;
    }
    return checksum;
}

int psnative_run_synthetic_proof(psnative_proof_result *result) {
    enum { DMA_BYTES = 16 * 1024 };
    uint8_t *guest_memory = (uint8_t *)calloc(1, DMA_BYTES);
    uint8_t *spu_local_store = (uint8_t *)calloc(1, PSNATIVE_SPU_LOCAL_STORE_SIZE);
    if (!guest_memory || !spu_local_store) {
        free(guest_memory);
        free(spu_local_store);
        if (result) {
            memset(result, 0, sizeof(*result));
            result->abi = PSNATIVE_ENGINE_ABI;
            result->status = 1;
        }
        return 1;
    }

    /* PPU-style scalar/vector-ish register work over big-endian guest data. */
    uint64_t ppu_registers[8] = {0};
    for (uint32_t i = 0; i < DMA_BYTES / 8; ++i) {
        uint64_t value = 0x50534e4154495645ULL ^ ((uint64_t)i * 0x9e3779b97f4a7c15ULL);
        psnative_store_be64(guest_memory, i * 8, value);
        ppu_registers[i & 7] += psnative_load_be64(guest_memory, i * 8) >> (i & 31);
    }

    /* SPU DMA: main memory -> local store, transform, then mailbox result. */
    memcpy(spu_local_store, guest_memory, DMA_BYTES);
    for (uint32_t i = 0; i < DMA_BYTES / 4; ++i) {
        uint32_t value = psnative_load_be32(spu_local_store, i * 4);
        value = (value << 5) | (value >> 27);
        value ^= 0xa5a5a5a5u + i;
        psnative_store_be32(spu_local_store, i * 4, value);
    }

    uint32_t ppu_checksum = 0;
    for (int i = 0; i < 8; ++i) {
        ppu_checksum ^= (uint32_t)(ppu_registers[i] >> 32) ^ (uint32_t)ppu_registers[i];
    }
    uint32_t spu_checksum = checksum_words(spu_local_store, DMA_BYTES);
    uint32_t mailbox = spu_checksum ^ ppu_checksum ^ PSNATIVE_ENGINE_ABI;

    if (result) {
        result->abi = PSNATIVE_ENGINE_ABI;
        result->ppu_checksum = ppu_checksum;
        result->spu_checksum = spu_checksum;
        result->dma_bytes = DMA_BYTES;
        result->mailbox_value = mailbox;
        result->status = 0;
    }

    free(guest_memory);
    free(spu_local_store);
    return (ppu_checksum != 0 && spu_checksum != 0 && mailbox != 0) ? 0 : 2;
}

int psnative_synthetic_proof_status(void) {
    psnative_proof_result result;
    return psnative_run_synthetic_proof(&result);
}
