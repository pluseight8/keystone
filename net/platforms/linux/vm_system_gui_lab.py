#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Click the real system console buttons as an ordinary user in a disposable guest."""

import sys
from pathlib import Path

from system_gui import Console, GLib, Gtk, check_environment


def exercise(action):
    check_environment()
    if not Path("/mnt/knp-seed/knp-nm-acceptance").is_file():
        raise SystemExit("dedicated acceptance guest required")
    expected = {
        "start": ("active", "active", "active"),
        "pause": ("inactive", "active", "active"),
        "restore": ("inactive", "inactive", "inactive"),
    }[action]
    app = Console()
    clicked = False
    result = []

    def step():
        nonlocal clicked
        if not app.get_active_window() or app.busy:
            return True
        if not clicked:
            if action == "restore":
                # Dismissing the prompt must not submit any system action.
                app.restore.emit("clicked")
                app.dialog.response(Gtk.ResponseType.CANCEL)
                assert app.dialog is None and not app.busy
            getattr(app, action).emit("clicked")
            if action == "restore":
                app.dialog.response(Gtk.ResponseType.ACCEPT)
            clicked = True
            return True
        result.append((app.states, app.notice.get_text()))
        app.window.close()
        return False

    GLib.timeout_add(100, step)
    app.run([sys.argv[0]])
    assert result == [(expected, "")], result


if __name__ == "__main__":
    exercise(sys.argv[1])
