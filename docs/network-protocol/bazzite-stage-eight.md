# Keystone на Bazzite GNOME

На Bazzite основной вариант для испытаний — переносимый клиент одного пользователя. Он запускает новое приложение в отдельном сетевом пространстве имён. Системные маршруты, DNS, службы и базовый образ остаются прежними. Выход в интернет требует проверенного профиля и согласия оператора выхода. Установка не создаёт профиль, ключ устройства или подключение.

## Рабочее окружение

Проверенная конфигурация включает Bazzite 45.20261207 Silverblue x86-64, ядро 7.3.6, GNOME Wayland, SELinux Enforcing, Secure Boot, firewalld и NetworkManager. Для клиента нужны Python 3.12 или новее с PyGObject, GTK 4, libadwaita, iproute, nftables, util-linux, пользовательские пространства имён и доступ к TUN. Для установки нужен desktop-file-validate. Ручной лимит отправки доступен при наличии tc. Для автоматического определения тарифа нужен libnm. При неизвестной стоимости действует экономия.

[Образ Fedora 45](../../net/platforms/linux/fedora/Containerfile) фиксирует исходный образ по digest и Rust 1.99.1. Версии пакетов Fedora зависят от даты обновления зеркала. Команды запускаются из корня проверенного полного репозитория. Сборка и тест пакетов выполняются в одноразовом rootless-контейнере. Для SELinux используйте отдельную копию без жёстких ссылок, чтобы не перемаркировать основной каталог. Не передавайте контейнеру домашний каталог, профили или сокет Podman.

```sh
lab=$(mktemp -d)
git clone --local --no-hardlinks . "$lab/source"
podman build -t localhost/keystone-dev:45 net/platforms/linux/fedora
podman run --rm -v "$lab/source:/src:ro,Z" localhost/keystone-dev:45 \
    net/platforms/linux/fedora/package_lab.sh
```

Контейнер собирает клиент из зафиксированного Cargo.lock. Затем проверяет два локальных выпуска, переключение версий, удаление и целостность исполняемых файлов. Тест RPM использует временный ключ внутри удаляемого контейнера. Нет доверенной подписи для распространения. Не устанавливайте тестовый RPM на основной образ. Пакет Arch по-прежнему собирается в Arch с помощью `arch/build_package.py` без параметра формата.

## Сборка переносимой версии

На машине разработчика с GCC, Git, rustup, tar и desktop-file-utils можно подготовить локальный архив. Используйте чистую проверенную ревизию. Хеш локальной сборки позволяет проверить копию. Подлинность внешнего пакета требует независимого доверенного источника.

```sh
rustup toolchain install 1.99.1 --profile minimal --component rustfmt,clippy
export RUSTUP_TOOLCHAIN=1.99.1
cargo fetch --locked --target x86_64-unknown-linux-gnu --manifest-path net/Cargo.toml
cargo test --locked --manifest-path net/Cargo.toml --workspace --all-targets
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node
bin=net/target/release/keystone-node
out=$(mktemp -d)
python3 net/platforms/linux/arch/build_package.py --format portable \
    --worker-commit "$(git rev-parse HEAD)" --binary "$bin" \
    --worker-sha256 "$(sha256sum "$bin" | cut -d' ' -f1)" --output "$out"
```

## Установка и запуск

Задайте `archive` и `digest` по проверенному архиву и его SHA-256. Установщик сверит байты до распаковки, выполнит локальные проверки и добавит пункт **Keystone** в меню приложений GNOME. Запускать от обычного пользователя.

```sh
installer=net/platforms/linux/fedora/portable.py
python3 "$installer" install "$archive" --sha256 "$digest"
python3 "$installer" check
```

1. Выберите [приватный профиль](../../net/platforms/linux/README.md#saved-application-connections) с закреплёнными контактами, адресами и DNS. Сохраните прежний закрытый каталог устройства. Не заменяйте отсутствующий ключ автоматически.
2. Укажите команду запуска отдельного процесса. Окно, переданное ранее запущенному браузеру, может остаться вне защиты. Файловые сокеты и вызовы служб рабочего стола тоже выходят за пределы сетевой изоляции.
3. Выберите режим. Экономия уменьшает фоновую активность. Обычный режим и низкая задержка доступны на активном Wi-Fi или Ethernet, когда NetworkManager явно подтверждает безлимитное соединение и полную связность. Предполагаемый тариф не подходит. При изменении условий клиент обновляет настройки личного трафика через локальный интерфейс своего процесса. Транзит и обслуживание чужого выхода остаются выключенными.
4. Нажмите **Запустить с защитой**. Проверяйте отдельно активный режим, подлинность выхода и внешний ответ. При недоступности выхода у приложения нет запасного прямого маршрута. Закройте приложение кнопкой остановки перед заменой версии.

## Обновление, восстановление и удаление

Повторите установку с проверенными новым архивом и хешем. Каталог версии выбирается одной заменой ссылки `current`. Предыдущие версии остаются до удаления. Для возврата к ранее проверенной версии повторите установку с соответствующим архивом, предварительно проверив допустимость этой версии. После обновления Bazzite запустите `check`. Он проверит содержимое текущей версии, запуск программ и восстановит пропавшую ссылку в меню. Если отсутствуют зависимости, восстановите их в окружении запуска и повторите тест приложения. Не выключайте защиту ОС.

```sh
python3 net/platforms/linux/fedora/portable.py check
python3 net/platforms/linux/fedora/portable.py remove
```

Последняя команда удаляет только управляемые версии и ссылку меню. Установщик откажется удалять изменённое дерево или заменять посторонний ярлык. Храните профили и каталог устройства отдельно от `$XDG_DATA_HOME/keystone-scope` (обычно `~/.local/share/keystone-scope`). Это установка доверенных локальных сборок. Она не реализует подписанную доставку обновлений по сети.

## Испытания на хосте

Для GTK нужен Xvfb, для теста лимита нужен tc из iproute-tc. На этой машине недостающие инструменты извлечены из проверенных Fedora RPM в частный каталог разработчика. Запускайте команды с доступными в PATH инструментами. При изменении хоста сначала проверьте изолированное приложение.

```sh
python3 net/platforms/linux/fedora/test_modes.py
python3 net/platforms/linux/network_status_lab.py
python3 net/platforms/linux/client_gui_lab.py --binary "$bin" --paced
python3 net/platforms/linux/full_ip_lab.py --binary "$bin" --saved-profile
for outer in tls quic; do
    python3 net/platforms/linux/ipv6_pmtu_lab.py --binary "$bin" --outer "$outer"
done
```

Для Android используются JDK 17, SDK 35, build-tools 35.0.0, NDK 28.2.13676358, Kotlin из Gradle 8.13 и Rust targets aarch64-linux-android и x86_64-linux-android. [Сборка и правила обновления](../../net/platforms/android/README.md#build). Системная защита остаётся только в [выделенной VM](linux-vm-stage-eight.md). Проверка контейнера не подтверждает поведение сетевого стека хоста.
