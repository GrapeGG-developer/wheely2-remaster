# GEM Updater (stable channel)

`GEM.Updater.exe` is a separate, mandatory Windows updater. It does **not**
update itself: its executable is excluded from standard entries, component
entries, and file-list entries, and the installer checks the destination again
before replacement. The legacy name `GEM Updater.exe` is rejected as well.

## Update flow

1. `Wheely.Remastered.exe` reads the HTTPS manifest but never installs an update
   itself. Legacy spaced executable names remain a migration fallback.
2. A pending engine, game, launcher, license, or additional component disables
   the Play button. A failed manifest check also fails closed.
3. The launcher starts `GEM.Updater.exe` with the launcher PID and installation
   paths.
4. The updater downloads and authenticates every pending asset into a staging
   directory before replacing installed components.
5. W2R/Flash packages are checked against every payload hash and extracted with
   traversal/symlink protection. `License.grp` is additionally authenticated as
   an exact 47 MiB g/s container.
6. If the launcher itself is being updated, the updater asks it to close, waits
   for the executable handle to be released, installs the new launcher, records
   the new state, and starts it again.
7. The launcher repeats the manifest and license checks before every GEM launch.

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
    "version": "1.0.0",
    "stable": true,
    "self_update": false
  }
}
```

The `updater` object is informational only. Generic update paths are confined
to the installation directory; absolute paths, `..`, drive-qualified paths, and
updater executable names are rejected.

## Logs and diagnostics

The updater writes `runtime/updater.log` and shows its status in a windowed GUI.
The launcher writes `runtime/state.json`, `runtime/gem.log` (from GEM), and the
GUI diagnostic panel. No console window is required for normal operation.
