#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/*
 * GEM Native Engine (C foundation)
 * - Checks the License.grp container shape and its g/s-only representation.
 * - Parses FWS/CWS/ZWS SWF headers without starting Ruffle.
 * The Python launcher/engine performs full encrypted-payload HMAC verification.
 */

#define GRP_EXPECTED_SIZE 49283072L /* exactly 47 MiB */

static unsigned char decode_gs_byte(const char *encoded) {
    unsigned char value = 0;
    int i;
    for (i = 0; i < 8; ++i) {
        if (encoded[i] != 'g' && encoded[i] != 's') return 0;
        value = (unsigned char)((value << 1) | (encoded[i] == 's' ? 1 : 0));
    }
    return value;
}

static int check_grp(const char *path) {
    FILE *f = fopen(path, "rb");
    unsigned char buffer[8192];
    char header[25 * 8 + 1];
    static const unsigned char magic[5] = {'G', 'R', 'P', '1', 1};
    size_t n;
    long file_len;
    int i;

    if (!f) return 0;
    if (fseek(f, 0, SEEK_END) != 0 || (file_len = ftell(f)) != GRP_EXPECTED_SIZE ||
        fseek(f, 0, SEEK_SET) != 0) {
        fclose(f);
        return 0;
    }
    n = fread(header, 1, sizeof(header) - 1, f);
    if (n != sizeof(header) - 1) {
        fclose(f);
        return 0;
    }
    header[n] = '\0';
    for (i = 0; i < 5; ++i) {
        if (decode_gs_byte(header + i * 8) != magic[i]) {
            fclose(f);
            return 0;
        }
    }
    if (fseek(f, 0, SEEK_SET) != 0) {
        fclose(f);
        return 0;
    }
    while ((n = fread(buffer, 1, sizeof(buffer), f)) > 0) {
        size_t j;
        for (j = 0; j < n; ++j) {
            if (buffer[j] != 'g' && buffer[j] != 's') {
                fclose(f);
                return 0;
            }
        }
    }
    if (ferror(f)) {
        fclose(f);
        return 0;
    }
    fclose(f);
    return 1;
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
    const char *license_path;

    if (argc < 2) {
        fprintf(stderr, "GEM Native Engine cannot be launched directly.\n");
        fprintf(stderr, "Usage: %s <game.swf> [License.grp]\n", argv[0]);
        return 2;
    }

    swf_path = argv[1];
    license_path = (argc >= 3) ? argv[2] : "License.grp";
    if (!check_grp(license_path)) {
        fprintf(stderr, "[GEM-C] License.grp header/alphabet check failed: %s\n", license_path);
        return 3;
    }

    printf("[GEM-C] License.grp header OK (%s)\n", license_path);
    printf("[GEM-C] Engine foundation v0.2.0 (native C SWF core)\n");
    return inspect_swf_header(swf_path);
}
