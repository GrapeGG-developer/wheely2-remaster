# Wheely 2 Remaster — PC / GEM Engine

PC-версия ремастера классической Flash-игры **Wheely 2** на форке **Ruffle** с брендингом **GEM Engine · GrapeScript© Corporation**.

## Что входит в репозиторий

```text
wheely2-remaster/
├── engine/gem.py              # GEM.exe entrypoint: LFG v2, W2R/.flash, graphics fallback
├── launcher/launcher.py       # Windows dark-mode launcher and safe updater
├── gem_native/                # native C SWF/LFG header foundation
├── tools/                     # SWF, W2R and license utilities
├── mods/ overrides/ levels/   # optional game content and overrides
├── tests/test_pc.py           # PC regression tests (standard library only)
├── updater/manifest.json      # engine/game update manifest
└── .github/workflows/         # PC tests and Windows release build
```

## Быстрый запуск из исходников

```bash
python3 -m unittest discover -s tests -v
python3 engine/gem.py path/to/game.swf
```

Для собранной Windows-версии запускается `Wheely Remastered.exe`. Она проверяет `LFG.bin`, загружает обновления из GitHub Releases и запускает `GEM.exe`.

## Режимы запуска

- **Legacy SWF** — запускает извлечённый `game.swf`.
- **Flash Ultra** — использует GEM `.flash` контейнер. Если готового контейнера нет, лаунчер создаёт его локально из текущего SWF.

Важно: `--frame-rate` намеренно **не** передаётся в движок. Изменение кадра таймлайна SWF ускоряет игровую логику; родной режим Wheely 2 остаётся на 35 FPS, а 60 FPS является только подсказкой рендера.

## Безопасность пакетов и обновлений

- LFG v2 проверяется по сигнатуре, длине, HMAC-SHA256 и расшифрованной полезной нагрузке.
- W2R/.flash архивы проверяются по манифесту, размеру и SHA-256 записи.
- Распаковка ZIP отклоняет абсолютные пути, `..`, пути с дисками и символические ссылки.
- Загрузки идут во временный файл и заменяют установленный файл только после проверки хеша.
- Неудачное необязательное обновление не мешает запуску текущей версии.
- При старте на Windows используются **DX12 → OpenGL → Vulkan**; последующие краши игры не вызывают цикл перезапусков.

## Native C foundation

```bash
cd gem_native
make
./gem ../assets/wheely-21-clean.swf ../LFG.bin
make clean
```

C-модуль проверяет LFG header/length и SWF signature/header. Полная HMAC-проверка выполняется Python entrypoint.

## PC-релизы

Тег `v*` запускает один Windows workflow: тесты → pinned `gem-engine` artifact → `GEM.exe` → `Wheely Remastered.exe` → GitHub Release.

После сборки обновите `updater/manifest.json` с версией и SHA-256 `GEM.exe`; лаунчер читает его с `raw.githubusercontent.com`.
