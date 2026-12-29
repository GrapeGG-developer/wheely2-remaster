# Спецификация нового формата `.flash` (GEM Engine Container v1)

`.flash` — открытый скоростной контейнер для игр на движке **GEM Engine** (**GrapeScript© Corporation**), заменяющий устаревший `.swf` с поддержкой модов, оверрайдов графики, настраиваемого FPS и встроенной проверки целостности.

## Структура контейнера (ZIP без лишнего пережатия)

```
game.flash
├── gem.json                # Манифест игры (версия, FPS, разрешение, графика, моды)
├── core/
│   └── game.swf            # Основной байткод/ассеты (мигрированный SWF)
├── mods/                   # Пользовательские моды и патчи (включаются по порядку)
├── overrides/              # Замены текстур, звуков и шрифтов
│   ├── images/
│   └── sounds/
├── locales/                # Локализации (ru.json, en.json)
└── splash/                 # Экран загрузки GEM Engine (логотип + фон)
```

## Формат `gem.json`

```json
{
  "format": "flash",
  "format_version": 1,
  "engine": "GEM Engine",
  "vendor": "GrapeScript© Corporation",
  "id": "wheely2-remaster",
  "title": "Wheely 2 Remastered",
  "version": "1.0.0",
  "entry": "core/game.swf",
  "compat_mode": "legacy_swf",
  "display": {
    "width": 640,
    "height": 480,
    "fps": 35,
    "render_target_fps": 60,
    "scale_mode": "show_all",
    "msaa": 4,
    "backend": "auto"
  },
  "mods_enabled": true,
  "debug_panel": true,
  "files": {
    "core/game.swf": {
      "size": 0,
      "sha256": ""
    }
  }
}
```

`display.fps` — родная частота таймлайна SWF. GEM Engine не передаёт его в
`--frame-rate`, потому что это меняет скорость игровой логики.
`render_target_fps` — только подсказка рендера. `backend: "auto"` позволяет
GEM Engine выбрать доступный графический бэкенд.
