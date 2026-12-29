#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/*
 * GEM Native Engine (C foundation)
 * - Validates the LFG.bin v2 header and payload length.
 * - Parses FWS/CWS/ZWS SWF headers without starting Ruffle.
 * The Python launcher performs the full HMAC-SHA256 verification.
 */

static const unsigned char LFG_MAGIC[7] = {'G', 'E', 'M', 'L', 'F', 'G', 0x01};

static int check_lfg(const char *path) {
    FILE *f = fopen(path, "rb");
    unsigned char hdr[9];
    size_t n;
    uint16_t enc_len;
    long file_len;

    if (!f) return 0;
    n = fread(hdr, 1, sizeof(hdr), f);
    if (n != sizeof(hdr) || memcmp(hdr, LFG_MAGIC, sizeof(LFG_MAGIC)) != 0) {
        fclose(f);
        return 0;
    }
    enc_len = (uint16_t)hdr[7] | ((uint16_t)hdr[8] << 8);
    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return 0;
    }
    file_len = ftell(f);
    fclose(f);
    /* magic + uint16 length + encrypted payload + HMAC-SHA256 */
    return enc_len > 0 && file_len == (long)(sizeof(hdr) + enc_len + 32);
}

static int inspect_swf_header(const char *path) {
    FILE *f = fopen(path, "rb");
    unsigned char hdr[8];
    uint32_t file_len;
    long actual_len;

    if (!f) {
        fprintf(stderr, "[GEM-C] Cannot open SWF: %s\n", path);
        return 1;
    }
    if (fread(hdr, 1, 8, f) != 8) {
        fclose(f);
        fprintf(stderr, "[GEM-C] Invalid or truncated SWF header\n");
        return 1;
    }
    if (memcmp(hdr, "FWS", 3) != 0 && memcmp(hdr, "CWS", 3) != 0 &&
        memcmp(hdr, "ZWS", 3) != 0) {
        fclose(f);
        fprintf(stderr, "[GEM-C] Unsupported SWF signature\n");
        return 1;
    }
    if (fseek(f, 0, SEEK_END) != 0 || (actual_len = ftell(f)) < 0) {
        fclose(f);
        fprintf(stderr, "[GEM-C] Cannot determine SWF size\n");
        return 1;
    }
    fclose(f);

    file_len = (uint32_t)hdr[4] | ((uint32_t)hdr[5] << 8) |
               ((uint32_t)hdr[6] << 16) | ((uint32_t)hdr[7] << 24);
    if (file_len < 8 || (hdr[0] == 'F' && (uint32_t)actual_len < file_len)) {
        fprintf(stderr, "[GEM-C] Invalid SWF declared length\n");
        return 1;
    }
    printf("[GEM-C] SWF Signature: %c%c%c | Flash v%u | Uncompressed: %.2f MB\n",
           hdr[0], hdr[1], hdr[2], (unsigned)hdr[3], (double)file_len / (1024.0 * 1024.0));
    return 0;
}

int main(int argc, char **argv) {
    const char *swf_path;
    const char *lfg_path;

    if (argc < 2) {
        fprintf(stderr, "GEM Native Engine cannot be launched directly.\n");
        fprintf(stderr, "Usage: %s <game.swf> [LFG.bin]\n", argv[0]);
        return 2;
    }

    swf_path = argv[1];
    lfg_path = (argc >= 3) ? argv[2] : "LFG.bin";
    if (!check_lfg(lfg_path)) {
        fprintf(stderr, "[GEM-C] License header check failed: %s\n", lfg_path);
        return 3;
    }

    printf("[GEM-C] License header OK (%s)\n", lfg_path);
    printf("[GEM-C] Engine foundation v0.1.0 (native C SWF core)\n");
    return inspect_swf_header(swf_path);
}
