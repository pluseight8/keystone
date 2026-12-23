# Keystone

Инструкции действуют во всём репозитории. Приоритеты проекта — Bazzite Linux и Android. Сохраняйте совместимость Windows, macOS и iOS.

## С чего начать

1. Проверьте ветку, текущий коммит и незавершённые изменения через `git status -sb` и `git log -1 --oneline`. Сохраните чужие изменения.
2. Прочитайте [правила участия](CONTRIBUTING.md), [модель угроз](docs/network-protocol/threat-model.md) и [журнал готовности](docs/network-protocol/daily-readiness.md).
3. Найдите затронутый компонент в таблице. Воспроизведите проблему в изоляции, добавьте регрессионный тест, внесите исправление и повторите проверку.

## Карта файлов

| Путь | Назначение |
| --- | --- |
| [README.md](README.md) | Режимы работы и ограничения клиентов |
| [docs/network-protocol/specification.md](docs/network-protocol/specification.md) | Формат сообщений и совместимость протокола |
| [net/Cargo.toml](net/Cargo.toml), [net/rust-toolchain.toml](net/rust-toolchain.toml) | Состав рабочего пространства и версия Rust |
| [keystone-proto](net/crates/keystone-proto/src) | Сообщения, идентификаторы, подписи |
| [keystone-transport](net/crates/keystone-transport/src) | QUIC, TLS, привязка транспорта |
| [keystone-router](net/crates/keystone-router/src), [keystone-policy](net/crates/keystone-policy/src) | Выбор маршрута, разрешения, лимиты |
| [keystone-node](net/crates/keystone-node/src) | Узел и CLI. Поиск соседей в `nearby.rs`, запуск Linux в `cli_join.rs`, передача IP в `ip_link.rs` |
| [keystone-ffi](net/crates/keystone-ffi/src) | Интерфейс ядра для нативных клиентов |
| [Linux](net/platforms/linux) | `client_gui.py` управляет интерфейсом, `participant.py` запускает узел, `vpn_underlay.py` проверяет VPN, `ip_client.py` изолирует приложение |
| [Сборка Linux](net/platforms/linux/arch/build_package.py), [установка](net/platforms/linux/fedora/portable.py) | Упаковка, проверка и смена версии на Bazzite |
| [Android](net/platforms/android) | `MainActivity.kt` управляет подключением, `LocalParticipant.kt` ведёт сеанс, `VpnProfile.kt` проверяет профиль, `native/` связывает Kotlin с Rust |
| [Windows](net/platforms/windows), [Apple](net/platforms/apple), [iOS](net/platforms/ios) | Wintun, Swift-клиент, Packet Tunnel |
| [Векторы](net/conformance), [симуляции](net/sim), [фаззинг](net/fuzz) | Совместимость и отдельные испытания |
| [CI](.github/workflows/network-protocol.yml) | Обязательные задания, матрица платформ и команды проверок |
| [Доказательства](docs/network-protocol/evidence) | Обезличенные результаты с привязкой к сборке |

## Подключение и безопасность

- Цель первого запуска — одно действие без ввода кодов и выбора файлов контактов. Проверяйте чистую установку, повторный запуск и обновление отдельно.
- Не подменяйте подтверждение узла доверием первому ответившему. При активном VPN проверяйте интерфейс и маршрут. При потере туннеля остановите сеанс. Не переходите на прямое соединение или локальный поиск.
- Различайте участие в локальной сети, защиту отдельного приложения и интернет-выход. Не включайте транзит или выход без разрешения. Ноль соседей не подтверждает защищённый доступ в интернет.
- Для обычного поиска на Linux и Android проверяйте смену ключа между сеансами. Сохраняйте привязки доверенных узлов. Учитывайте видимость IP и подписанных объявлений при описании приватности.
- Тестируйте на одноразовых ключах в изолированных сетях. Не запускайте публичную инфраструктуру. Не меняйте защиту хоста, маршруты пользователя и его ключи ради теста.
- Не публикуйте секреты, личные профили, сырые дампы или журналы устройств. Сообщайте о проблемах безопасности приватно по процедуре из CONTRIBUTING.md.
- При изменении протокола опишите поведение старых клиентов, сохраните существующие векторы и добавьте положительные и отрицательные примеры. Для изменения хранилища проверьте миграцию и откат.

## Проверки из корня репозитория

Для Rust используйте версию из `net/rust-toolchain.toml`. При изменении зависимостей обновите соответствующие файлы блокировки.

```bash
export RUSTUP_TOOLCHAIN=1.99.1
for manifest in net/Cargo.toml net/platforms/android/native/Cargo.toml net/fuzz/Cargo.toml; do
    cargo fmt --manifest-path "$manifest" --all -- --check || exit 1
done
cargo clippy --locked --manifest-path net/Cargo.toml --workspace --all-targets
cargo test --locked --manifest-path net/Cargo.toml --workspace
node net/conformance/check.mjs
python3 -B net/platforms/linux/test_participant.py
python3 -B -m unittest discover -s net/platforms/android -p 'test_*.py'
git diff --check
```

Выберите дополнительные проверки по изменённым компонентам.

- **Linux** — [подготовка Bazzite](docs/network-protocol/bazzite-stage-eight.md), `client_gui_lab.py` с режимами `--wayland --paced` и `--wayland --existing-vpn` по отдельности. Для установщика проверьте обновление и восстановление через `fedora/test_portable.py`.
- **Android** — [сборка и окружение](net/platforms/android/README.md), `emulator_nearby.py`, `emulator_existing_vpn.py` и `emulator_regression.py`. Не удаляйте установленное приложение из-за несовместимой тестовой подписи.
- **Сеть** — IPv4, IPv6, DNS, обрыв и восстановление, принудительная остановка, задержка под нагрузкой, Economy, Normal и Low Latency. Сохраняйте отрицательные результаты. Не ослабляйте тесты для прохождения CI.
- **Другие платформы** — [Windows](net/platforms/windows/README.md) и [Apple](net/platforms/apple/README.md). Отмечайте отдельно компиляцию, эмуляцию и проверку на физическом устройстве.

## Журнал и выпуск

Обновляйте журнал после каждого этапа. Записывайте статус, коммит, SHA-256 артефакта, среду, длительность, результат, ссылку на доказательства и следующий шаг. Не заменяйте исполняемый файл активного длительного теста. Проверяйте результаты Linux через `day_evidence.py`. Новая сборка требует отдельного прогона.

Публикуйте проверенные изменения в рабочей ветке. Сверяйте дерево с GitHub и проверяйте CI конкретного коммита. Стабильный выпуск требует закрытия критических и высокоприоритетных дефектов, обязательных проверок и испытаний целевых устройств. Успешная сборка сама по себе этого не подтверждает.
