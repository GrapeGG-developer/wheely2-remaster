# GEM Updater

`GEM.Updater.exe` is the separate Windows updater for Wheely Remastered. It
updates the engine, game, launcher, license, and additional components. Self-update
is available only through an explicit, trusted top-level manifest `updater`
entry; it is not enabled by a component name or by a generic path.

## Stable release versus local 2.0.0 draft

The published stable delivery and `updater/manifest.json` are intentionally left
unchanged: that manifest describes the published updater `1.0.0` with
`self_update: false`. The local source updater is version `2.0.0` and contains
the self-update implementation described below.

A local `2.0.0` manifest is **not ready for publication** until a real Windows
`GEM.Updater.exe` has been built and its actual URL, size, and SHA-256 have been
recorded. The SHA-256 of the older published executable must never be reused for
a new local executable. The release workflow must generate `dist/manifest.json`
from the actual built assets; copying the published manifest verbatim is not
acceptable. No release, overwrite, or publication is approved by this source
draft.

## Update flow

1. `Wheely.Remastered.exe` reads the HTTPS manifest but never installs an update
   itself. Legacy spaced executable names remain a compatibility fallback for
   launching old installations.
2. A pending engine, game, launcher, license, updater, or additional component
   disables the Play button. A failed manifest check also fails closed.
3. The launcher starts `GEM.Updater.exe` with the launcher PID and installation
   paths.
4. The updater downloads and authenticates every pending asset into a staging
   directory before replacing installed components. Package paths, duplicate or
   overlapping targets, CRC failures, and updater executables in generic packages are
   rejected during staging.
5. FLASH packages are checked against every payload hash and extracted with
   traversal/symlink protection. Game updates use a verified SWF asset; W2R is
   no longer supported. `License.grp` is additionally authenticated as
   an exact 47 MiB g/s container.
6. If the launcher itself is being updated, the updater asks it to close, waits
   for the executable handle to be released, installs the new launcher, and
   records the new state. State recording is part of the same transaction: a
   failed state write restores the previous executable or package. If an updater
   update is also pending, launcher restart is deferred until the updater
   handoff completes.
7. For an explicit updater self-update, a copied helper waits for the old updater
   process, verifies the staged SHA-256 again, atomically replaces the canonical
   `GEM.Updater.exe` with rollback and path confinement, records the new state,
   and starts the new updater. The deferred launcher is restarted only after
   those steps.
8. The launcher repeats the manifest and license checks before every GEM launch.

## Manifest entries

Standard entries are `engine`, `game`, `launcher`, and `license`. Additional
components can be placed in `components` (or a `files` list), with `url`,
`version`, `sha256`, optional `size`, and optional `path`:

```json
{
  "components": {
    "assets/example.txt": {
      "path": "assets/example.txt",
      "version": "1.0.0",
      "url": "https://example.invalid/example.txt",
      "sha256": "64-lowercase-hex-characters"
    }
  },
  "updater": {
    "version": "2.0.0",
    "url": "https://example.invalid/GEM.Updater.exe",
    "sha256": "64-lowercase-hex-characters",
    "self_update": true
  }
}
```

The updater example is a non-publishable schema example, not a real asset or
hash. A top-level updater object with `self_update: false` is informational and
is not planned. When self-update is enabled, the entry must have an HTTPS URL,
a valid SHA-256, and a target of `GEM.Updater.exe` at the installation root.
Generic `components`/`files` entries that target an updater or updater executable
are errors, and direct target resolution without the explicit trusted-updater flag
is rejected.
Generic update paths are confined to the installation directory; absolute paths,
`..`, drive-qualified paths, symlink aliases, and updater executable names are
rejected.

## 2.0.0 release preparation

The Windows release workflow runs `tools/prepare_pc_release.py` after building
the executables. It writes `dist/manifest.json` with actual asset URLs, sizes,
and SHA-256 values; it never overwrites the published `updater/manifest.json`.
The release uploads that file as `manifest.json`, and clients discover it through
`releases/latest/download/manifest.json`. The prepared 2.0.0 tag build explicitly enables self-update only after the new
updater hash has been calculated. This PC workflow does not build a new SWF, so
`--allow-published-game` explicitly retains the existing published SWF entry.
If 2.0.0 is meant to include a new full-mod game file, supply `--game-swf` with
a real SWF in `dist` and add that asset to the release files instead. W2R is not
accepted by the updater or release preparation.

## Logs and diagnostics

The updater writes `runtime/updater.log` and shows its status in a windowed GUI.
The launcher writes `runtime/state.json`, `runtime/gem.log` (from GEM), and the
GUI diagnostic panel. No console window is required for normal operation.
Self-update helper jobs and staged payloads are kept under
`runtime/updates/`; they are not trusted update targets.
