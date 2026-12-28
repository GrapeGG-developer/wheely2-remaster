#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/*
 * GEM Native Engine (C foundation)
 * - Refuses to launch without a game file argument
 * - Validates LFG.bin (GEMLFG\x01 magic + length check)
 * - Parses SWF header (FWS/CWS, Flash version, uncompressed size)
 */

static const unsigned char LFG_MAGIC[7] = {'G', 'E', 'M', 'L', 'F', 'G', 0x01};

static int check_lfg(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    unsigned char hdr[9];
    size_t n = fread(hdr, 1, sizeof(hdr), f);
    fclose(f);
    if (n != sizeof(hdr)) return 0;
    if (memcmp(hdr, LFG_MAGIC, sizeof(LFG_MAGIC)) != 0) return 0;
    uint16_t enc_len = (uint16_t)hdr[7] | ((uint16_t)hdr[8] << 8);
    return enc_len == 66;
}

static int inspect_swf_header(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) {
        fprintf(stderr, "[GEM-C] Cannot open SWF: %s\n", path);
        return 1;
    }
    unsigned char hdr[8];
    if (fread(hdr, 1, 8, f) != 8) {
        fclose(f);
        fprintf(stderr, "[GEM-C] Invalid SWF header\n");
        return 1;
    }
    fclose(f);

    uint32_t file_len = (uint32_t)hdr[4] | ((uint32_t)hdr[5] << 8) |
                        ((uint32_t)hdr[6] << 16) | ((uint32_t)hdr[7] << 24);
    printf("[GEM-C] SWF Signature: %c%c%c | Flash v%u | Uncompressed: %.2f MB\n",
           hdr[0], hdr[1], hdr[2], (unsigned)hdr[3], (double)file_len / (1024.0 * 1024.0));
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "GEM Native Engine cannot be launched directly.\n");
        fprintf(stderr, "Usage: %s <game.swf> [LFG.bin]\n", argv[0]);
        return 2;
    }

    const char *swf_path = argv[1];
    const char *lfg_path = (argc >= 3) ? argv[2] : "LFG.bin";

    if (!check_lfg(lfg_path)) {
        fprintf(stderr, "[GEM-C] License check failed: %s\n", lfg_path);
        return 3;
    }

    printf("[GEM-C] License header OK (%s)\n", lfg_path);
    printf("[GEM-C] Engine foundation v0.1.0 (native C SWF core)\n");
    return inspect_swf_header(swf_path);
}
