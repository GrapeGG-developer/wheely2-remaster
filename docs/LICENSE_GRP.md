# License.grp v1

`License.grp` is the mandatory PC license container for Wheely Remastered and
GEM Engine. The legacy `LFG.bin` v2 file is not accepted by either launch path.

## Exact size and alphabet

- File size: **49,283,072 bytes = 47 MiB** (`47 * 1024 * 1024`).
- Every byte of the file is either ASCII `g` (`0`) or ASCII `s` (`1`).
- Each binary byte is represented by eight characters, most-significant bit
  first. The encoded file is therefore exactly eight times the binary container
  size.

## Container and authentication

The binary container contains:

```text
GRP1 || 0x01 || 16-byte nonce || uint32-le plaintext length
      || HMAC-SHA256 counter-stream ciphertext || 32-byte HMAC-SHA256 tag
```

The plaintext starts with the Wheely/GEM license payload and is deterministically
zero-padded to the container size. Encryption uses an HMAC-SHA256 counter stream
with a domain-separated key. The tag authenticates the header and ciphertext.
Verification checks the exact size, alphabet, header, plaintext length, HMAC,
payload, and padding. A changed `g`/`s` character therefore invalidates the file.

This is a client-side license format, not a substitute for server-side DRM or a
secret that can be distributed without disclosure in a reverse-engineered
client. Private deployments should provision their own key.

## Tools

```bash
python3 tools/make_license.py License.grp
python3 -m unittest discover -s tests -v
```

The generator uses a random nonce by default. For a reproducible test container,
pass `--nonce` with exactly 32 hexadecimal characters and use a small `--size`
only in tests; production launches require the exact 47 MiB size.
