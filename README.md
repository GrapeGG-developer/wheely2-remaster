# Wheely 2 Remaster

Ремастер классической Flash-игры **Wheely 2** на базе форка **Ruffle** с собственным форматом пакета **`.w2r`** и встроенной системой автообновления (движок + игра) через **GitHub Releases**.

## Структура проекта

```
wheely2-remaster/
├── docs/
│   └── W2R_FORMAT.md       # Спецификация формата пакета .w2r
├── tools/
│   ├── swf_info.py         # Инспектор SWF (версия, FPS, теги, AS3)
│   └── pack_w2r.py         # Сборка и распаковка .w2r с проверкой SHA-256
├── updater/
│   └── manifest.json       # Пример манифеста автообновлений (движок + игра)
├── assets/                 # Локальный wheely-21.swf (не коммитится в git)
└── .github/workflows/
    └── release.yml         # Автосборка и публикация релизов на GitHub
```

## Быстрый старт

### 1. Инспекция SWF
```bash
python3 tools/swf_info.py assets/wheely-21.swf
```

### 2. Сборка пакета `.w2r`
```bash
python3 tools/pack_w2r.py pack assets/wheely-21.swf dist/wheely2-0.1.0.w2r --version 0.1.0
```

### 3. Проверка/распаковка пакета `.w2r`
```bash
python3 tools/pack_w2r.py verify dist/wheely2-0.1.0.w2r
```

## Дорожная карта
- [x] Загрузка и анализ `wheely-21.swf` (CWS v15, AS3, 35 FPS, 4003 тега)
- [x] Спецификация формата `.w2r` и утилиты сборки/проверки
- [x] Манифест и GitHub Actions workflow для автообновлений
- [ ] Декомпиляция AS3 (`DoABC`) и извлечение ассетов (FFDec)
- [ ] Форк Ruffle для Windows 10 с загрузчиком `.w2r` и встроенным апдейтером
- [ ] Этап 1: 1:1 запуск в лаунчере с автообновлением
- [ ] Этап 2: 60 FPS, HD-ассеты, правки уровней и новый контент
