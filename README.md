# Wheely 2 Remaster — PC / GEM Engine

PC-версия ремастера классической Flash-игры **Wheely 2** на форке **Ruffle**
с брендингом **GEM Engine · GrapeScript© Corporation**.

## Что входит в репозиторий

```text
wheely2-remaster/
├── engine/gem.py              # GEM.exe: License.grp, W2R/.flash, graphics fallback
├── engine/pc_license.py       # encrypted/authenticated g/s License.grp v1
├── launcher/launcher.py       # Neumorphism launcher and continuous license monitor
├── launcher/neo_ui.py         # soft-shadow Neumorphism widgets
├── updater/updater.py         # separate stable GEM.Updater.exe
├── pc_update.py               # shared safe download/package/update primitives
├── gem_native/                # native C SWF/License.grp header foundation
├── assets/icons/              # icons generated from the supplied car/GEM images
├── tools/                     # SWF, W2R, icon and license utilities
├── mods/ overrides/ levels/   # optional game content and overrides
├── tests/test_pc.py           # PC regression tests
├── updater/manifest.json      # engine/game/launcher/license update manifest
└── .github/workflows/         # PC tests and Windows release build
```

## Быстрый запуск из исходников

```bash
python3 -m unittest discover -s tests -v
python3 engine/gem.py path/to/game.swf
```

Для собранной Windows-версии запускается `Wheely.Remastered.exe`. Рядом с ней
должны находиться `GEM.exe`, `GEM.Updater.exe` и authenticated `License.grp`.
GitHub Release нормализует пробелы в именах assets к точкам; старые файлы с
пробелами поддерживаются как compatibility fallback при обновлении. Старый
`LFG.bin` больше не является лицензией запуска.

## Neumorphism и режимы запуска

Launched interface uses a light Neumorphism theme with soft shadows and separate
status/diagnostic cards. The Wheely icon is generated from the supplied car
image; the GEM engine/updater icons use the supplied GEM triangle image.

- **Legacy SWF** — запускает извлечённый `game.swf`.
- **Flash Ultra** — использует GEM `.flash` контейнер. Если готового контейнера
  нет, лаунчер создаёт его локально из текущего SWF.

`--frame-rate` намеренно **не** передаётся в движок. Изменение кадра таймлайна
SWF ускоряет игровую логику; родной режим Wheely 2 остаётся на 35 FPS, а 60 FPS
является только подсказкой рендера.

## Лицензия и непрерывная проверка

`License.grp` имеет ровно **47 MiB = 49,283,072 байта**, содержит только буквы
`g` и `s`, и проверяется по шифрованному контейнеру и HMAC-SHA256. Лаунчер
проверяет лицензию в фоновом потоке каждые три секунды и повторно перед каждым
запуском GEM. При повреждении файла запуск блокируется, а запущенный game
процесс завершается. Подробности: [docs/LICENSE_GRP.md](docs/LICENSE_GRP.md).

## Обновления

Обновления устанавливает только отдельный stable **`GEM.Updater.exe`**; он не
обновляет сам себя. Лаунчер не скачивает и не заменяет engine/game/launcher
самостоятельно.

Если в manifest есть неустановленное обновление, или манифест недоступен, кнопка
«Играть» блокируется. После установки updater лаунчер повторяет проверку.
Поддерживаются engine, game, launcher, license и дополнительные компоненты из
`components`/`files`. Подробности: [docs/UPDATER.md](docs/UPDATER.md).

## Безопасность пакетов и обновлений

- W2R/.flash архивы проверяются по манифесту, размеру и SHA-256 **каждого**
  payload-файла; неподписанные extra-файлы отклоняются.
- Распаковка ZIP отклоняет абсолютные пути, `..`, пути с дисками и символические
  ссылки; извлечение транзакционное.
- Загрузки идут во временный файл, проверяются размером и SHA-256, затем
  атомарно заменяются.
- `GEM.Updater.exe` (и legacy-имя `GEM Updater.exe`) исключены из всех update
  plan и дополнительно проверяются перед заменой.
- При старте на Windows используются **DX12 → OpenGL → Vulkan**; последующие
  краши игры не вызывают цикл перезапусков.
- GEM, launcher и updater собираются с `--windowed`; ядро получает перенаправленный
  stdout и создаётся с `CREATE_NO_WINDOW`, поэтому не подключает консоль родителя.

## Native C foundation

```bash
cd gem_native
make
./gem ../assets/wheely-21-clean.swf ../License.grp
make clean
```

C-модуль проверяет License.grp header/size/alphabet и SWF signature/header.
Полная HMAC-проверка выполняется Python entrypoint.

## PC-релизы

Тег `v*` запускает Windows workflow: тесты → pinned `gem-engine` `gem-0.6.0` →
`GEM.exe` → `Wheely.Remastered.exe` → `GEM.Updater.exe` → GitHub Release.
PyInstaller hidden imports включают Pillow Tk backend для Neumorphism.

После сборки обновите `updater/manifest.json` с версиями, URL и SHA-256 всех
компонентов, включая `License.grp`; лаунчер читает его с
`raw.githubusercontent.com`.

**Миграция:** пользователям старого `LFG.bin` release нужно один раз заменить
полный PC-бандл на новую версию, поскольку новый launch path намеренно не
принимает legacy-лицензию.
