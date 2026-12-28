# Android-порт Wheely 2 Remastered (GEM Engine)

## Вариант 1 — Быстрый (WebAssembly / PWA + TWA)
1. Сборка веб-версии `gem-engine` в WebAssembly (`wasm32-unknown-unknown`).
2. Загрузка `wheely2.flash` локально или с GitHub Releases.
3. Упаковка в Android APK/AAB через Capacitor или Bubblewrap (TWA).

## Вариант 2 — Нативный Android (Rust NDK)
1. Использование Android-таргета форка `GrapeGG-developer/gem-engine` (`wgpu` Vulkan/GLES).
2. Сенсорный оверлей управления (тап = клик, виртуальные кнопки для песочницы).
3. Поддержка зашифрованного `LFG.bin` v2 и папки модов `mods/`.
