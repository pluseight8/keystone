# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Entry point inside the offline desktop installer. Never start a network session."""

import locale
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def notify(english, russian):
    message = russian if (locale.getlocale()[0] or "").startswith("ru") else english
    print(message, flush=True)
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        try:
            subprocess.run(["/usr/bin/notify-send", "Keystone", message], timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


def install():
    if os.geteuid() == 0 or len(sys.argv) != 1 or not sys.flags.isolated:
        raise ValueError("run the installer directly as a desktop user")
    import portable

    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if not data.is_absolute():
        raise ValueError("XDG_DATA_HOME must be absolute")
    with zipfile.ZipFile(sys.argv[0]) as package, tempfile.TemporaryDirectory() as work:
        digest = package.read("payload.sha256").decode("ascii")
        archive = Path(work) / "payload.tar"
        archive.write_bytes(package.read("payload.tar"))
        portable.manage(data, "install", archive, digest)


if __name__ == "__main__":
    try:
        install()
    except Exception as error:
        notify("Installation failed. Run the installer in a terminal to see details.",
               "Установка не удалась. Запустите установщик в терминале для диагностики.")
        sys.exit(str(error))
    notify("Installed. Choose Keystone — Connect in the application menu.",
           "Установлено. Выберите «Keystone — Подключиться» в меню приложений.")
