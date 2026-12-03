#!/usr/bin/env python3
"""Tray controller for Snow Desktop.

Uses a StatusNotifierItem via AyatanaAppIndicator3 when an SNI host is
available (Quickshell, Waybar, KDE, XFCE, ...), and falls back to a classic
XEmbed Gtk.StatusIcon on X11 desktops without one.  The menu starts/stops the
snowfall and changes intensity, amount of flakes and layer.  State lives in
~/.config/snow-desktop/state.json.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as AppIndicator
    except (ValueError, ImportError):
        AppIndicator = None

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

try:
    from gi.repository import GLibUnix  # noqa: E402
except ImportError:
    GLibUnix = None

APP_DIR = Path(__file__).resolve().parent
SNOW = APP_DIR / "snow.py"
LOG_FILE = APP_DIR / "snow.log"
STATE_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snow-desktop"
STATE_FILE = STATE_DIR / "state.json"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "snow-desktop"
ICON_FILE = CACHE_DIR / "icon.png"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
LOCK_FILE = RUNTIME_DIR / f"snow-desktop-{os.getuid()}.lock"
TRAY_LOCK_FILE = RUNTIME_DIR / f"snow-desktop-tray-{os.getuid()}.lock"

INTENSITIES = [
    ("Тихий", 0.35, 0.65),
    ("Обычный", 1.0, 1.0),
    ("Сильный", 1.8, 1.4),
    ("Шторм", 3.0, 1.9),
]
AMOUNTS = [
    ("Авто", 0),
    ("Мало", 150),
    ("Средне", 300),
    ("Много", 500),
    ("Очень много", 800),
    ("Метель", 1200),
]
LAYERS = [
    ("Поверх окон", "overlay"),
    ("На обоях", "bottom"),
]
DEFAULTS = {
    "enabled": True,
    "intensity": 1,
    "flakes": 0,
    "layer": "overlay",
    "fps": 60,
    "pause_fullscreen": True,
}


def acquire_tray_lock():
    """Keep a second tray (systemd + XDG autostart) from duplicating."""
    try:
        TRAY_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        lock = open(TRAY_LOCK_FILE, "w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock.write(str(os.getpid()))
        lock.flush()
        return lock
    except OSError:
        return None


def make_icon(size: int = 64) -> Image.Image:
    """A white snowflake on a soft blue badge."""
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = cy = s / 2.0

    for i in range(36, 0, -1):
        radius = s * 0.48 * i / 36.0
        alpha = int(10 + 55 * (1.0 - i / 36.0))
        draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            fill=(24, 78, 145, alpha),
        )
    draw.ellipse(
        (cx - s * 0.35, cy - s * 0.35, cx + s * 0.35, cy + s * 0.35),
        fill=(36, 110, 190, 95),
        outline=(170, 220, 255, 130),
        width=max(1, int(s * 0.008)),
    )

    white = (242, 249, 255, 255)
    arm = s * 0.33
    width = max(2, int(s * 0.030))
    for k in range(6):
        angle = -math.pi / 2 + k * math.pi / 3
        ex = cx + math.cos(angle) * arm
        ey = cy + math.sin(angle) * arm
        draw.line((cx, cy, ex, ey), fill=white, width=width)
        for frac in (0.55, 0.78):
            bx = cx + math.cos(angle) * arm * frac
            by = cy + math.sin(angle) * arm * frac
            for delta in (-0.62, 0.62):
                tx = bx + math.cos(angle + delta) * arm * 0.22
                ty = by + math.sin(angle + delta) * arm * 0.22
                draw.line((bx, by, tx, ty), fill=white, width=max(2, width - 2))
    dot = max(2, int(s * 0.035))
    draw.ellipse((cx - dot, cy - dot, cx + dot, cy + dot), fill=white)

    return img.resize((size, size), Image.Resampling.LANCZOS)


class SnowController:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._last_action = 0.0
        self.proc: subprocess.Popen | None = None
        self.indicator = None
        self.status_icon: Gtk.StatusIcon | None = None
        self.menu: Gtk.Menu | None = None
        self.state = self._load_state()

    # -- state --------------------------------------------------------------

    def _load_state(self) -> dict:
        state = dict(DEFAULTS)
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in DEFAULTS:
                    if key in data:
                        state[key] = data[key]
        except (OSError, ValueError):
            pass

        state["enabled"] = bool(state["enabled"])
        try:
            state["intensity"] = max(0, min(len(INTENSITIES) - 1, int(state["intensity"])))
        except (TypeError, ValueError):
            state["intensity"] = DEFAULTS["intensity"]
        try:
            state["flakes"] = max(0, min(3000, int(state["flakes"])))
        except (TypeError, ValueError):
            state["flakes"] = 0
        if state["layer"] not in ("overlay", "top", "bottom"):
            state["layer"] = "overlay"
        try:
            state["fps"] = max(10, min(144, int(state["fps"])))
        except (TypeError, ValueError):
            state["fps"] = 60
        state["pause_fullscreen"] = bool(state["pause_fullscreen"])
        return state

    def _save_state(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(STATE_FILE)

    # -- process ------------------------------------------------------------

    def _pid(self) -> int | None:
        try:
            pid = int(LOCK_FILE.read_text(encoding="utf-8").strip().split()[0])
        except (OSError, ValueError, IndexError):
            return None
        if pid <= 0:
            return None
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return None
        if b"snow.py" not in cmdline:
            return None
        return pid

    def running(self) -> bool:
        return self._pid() is not None

    def start(self) -> bool:
        with self._lock:
            if self.running():
                return True

            _label, wind, speed = INTENSITIES[self.state["intensity"]]
            args = [
                sys.executable,
                str(SNOW),
                "--layer",
                self.state["layer"],
                "--wind",
                str(wind),
                "--speed",
                str(speed),
                "--flakes",
                str(self.state["flakes"]),
                "--fps",
                str(self.state["fps"]),
            ]
            if not self.state["pause_fullscreen"]:
                args.append("--no-pause-fullscreen")

            try:
                with open(LOG_FILE, "ab", buffering=0) as log:
                    self.proc = subprocess.Popen(
                        args,
                        cwd=str(APP_DIR),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        close_fds=True,
                    )
            except OSError:
                self.proc = None
                return False

            self._last_action = time.monotonic()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if self.running():
                    return True
                if self.proc.poll() is not None:
                    break
                time.sleep(0.05)
            self.proc = None
            return False

    def stop(self) -> bool:
        with self._lock:
            pid = self._pid()
            if pid is not None:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if not self.running():
                        break
                    time.sleep(0.05)
                if self.running():
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if self.proc is not None:
                try:
                    self.proc.wait(timeout=0.5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                self.proc = None
            self._last_action = time.monotonic()
            return not self.running()

    def restart(self) -> bool:
        with self._lock:
            self.stop()
            return self.start()

    # -- menu callbacks -----------------------------------------------------

    def _on_toggle(self, item: Gtk.CheckMenuItem) -> None:
        with self._lock:
            self.state["enabled"] = item.get_active()
            self._save_state()
            ok = self.start() if self.state["enabled"] else self.stop()
        self.refresh()
        if not ok:
            self.notify("Не удалось запустить снег. Подробности в snow.log.")

    def _on_intensity(self, item: Gtk.RadioMenuItem, index: int, _value) -> None:
        if not item.get_active():
            return
        with self._lock:
            self.state["intensity"] = index
            self._save_state()
            ok = self.restart() if self.state["enabled"] else True
        self.refresh()
        if not ok:
            self.notify("Не удалось перезапустить снег. Подробности в snow.log.")

    def _on_amount(self, item: Gtk.RadioMenuItem, _index: int, value: int) -> None:
        if not item.get_active():
            return
        with self._lock:
            self.state["flakes"] = value
            self._save_state()
            ok = self.restart() if self.state["enabled"] else True
        self.refresh()
        if not ok:
            self.notify("Не удалось перезапустить снег. Подробности в snow.log.")

    def _on_layer(self, item: Gtk.RadioMenuItem, _index: int, value: str) -> None:
        if not item.get_active():
            return
        with self._lock:
            self.state["layer"] = value
            self._save_state()
            ok = self.restart() if self.state["enabled"] else True
        self.refresh()
        if not ok:
            self.notify("Не удалось перезапустить снег. Подробности в snow.log.")

    def _on_restart(self, _item) -> None:
        with self._lock:
            self.state["enabled"] = True
            self._save_state()
            ok = self.restart()
        self.refresh()
        if not ok:
            self.notify("Не удалось запустить снег. Подробности в snow.log.")

    def _on_quit(self, _item) -> None:
        self.quit()

    def quit(self) -> None:
        # Stop the snowfall but keep the desired state, so a systemd restart
        # (or the next login) brings it back exactly as the user left it.
        self._stop.set()
        with self._lock:
            self.stop()
        Gtk.main_quit()

    # -- UI -----------------------------------------------------------------

    def _is_wayland(self) -> bool:
        display = Gdk.Display.get_default()
        return bool(
            display
            and (display.get_name() or "").lower().startswith("wayland")
        )

    def _has_sni_host(self) -> bool:
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            return bool(bus.name_has_owner("org.kde.StatusNotifierWatcher"))
        except Exception:
            return False

    def _on_status_icon_popup(self, icon, button, activate_time) -> None:
        self._popup_status_menu(icon, button, activate_time)

    def _on_status_icon_activate(self, icon) -> None:
        self._popup_status_menu(icon, 1, Gtk.get_current_event_time())

    def _popup_status_menu(self, icon, button, activate_time) -> None:
        if self.menu is None:
            self.menu = self._build_menu()
        self.menu.popup(
            None, None, Gtk.StatusIcon.position_menu, icon, button, activate_time
        )

    def _tooltip(self) -> str:
        if not self.state["enabled"]:
            return "Снег выключен"
        amount = next(
            (label for label, value in AMOUNTS if value == self.state["flakes"]),
            f"{self.state['flakes']} шт.",
        )
        intensity = INTENSITIES[self.state["intensity"]][0]
        return f"Снег включён · {amount} · {intensity}"

    def refresh(self) -> None:
        GLib.idle_add(self._refresh_now)

    def _refresh_now(self) -> bool:
        if self._stop.is_set():
            return False
        title = self._tooltip()
        if self.indicator is not None:
            self.indicator.set_title(title)
        if self.status_icon is not None:
            self.status_icon.set_tooltip_text(title)
        self.menu = self._build_menu()
        if self.indicator is not None:
            self.indicator.set_menu(self.menu)
        return False

    def _radio_submenu(self, title: str, entries, current, callback) -> Gtk.MenuItem:
        submenu = Gtk.Menu()
        group = None
        for index, (label, value) in enumerate(entries):
            item = Gtk.RadioMenuItem(label=label)
            if group is None:
                group = item
            else:
                item.join_group(group)
            if value == current:
                item.set_active(True)
            item.connect("activate", callback, index, value)
            submenu.append(item)
        parent = Gtk.MenuItem(label=title)
        parent.set_submenu(submenu)
        return parent

    def _build_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()

        toggle = Gtk.CheckMenuItem(label="Снег включён")
        toggle.set_active(self.state["enabled"])
        toggle.connect("toggled", self._on_toggle)
        menu.append(toggle)
        menu.append(Gtk.SeparatorMenuItem())

        menu.append(
            self._radio_submenu(
                "Интенсивность",
                [(label, i) for i, (label, _w, _s) in enumerate(INTENSITIES)],
                self.state["intensity"],
                self._on_intensity,
            )
        )
        menu.append(
            self._radio_submenu(
                "Количество снежинок",
                AMOUNTS,
                self.state["flakes"],
                self._on_amount,
            )
        )
        menu.append(
            self._radio_submenu(
                "Слой",
                LAYERS,
                self.state["layer"],
                self._on_layer,
            )
        )
        menu.append(Gtk.SeparatorMenuItem())

        restart = Gtk.MenuItem(label="Перезапустить снег")
        restart.connect("activate", self._on_restart)
        menu.append(restart)

        quit_item = Gtk.MenuItem(label="Выход")
        quit_item.connect("activate", self._on_quit)
        menu.append(quit_item)

        menu.show_all()
        return menu

    def notify(self, message: str) -> None:
        try:
            subprocess.Popen(
                ["notify-send", "-a", "Снег", "-i", str(ICON_FILE), "Снег", message],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass

    # -- lifecycle ----------------------------------------------------------

    def boot(self) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        make_icon().save(ICON_FILE)

        if AppIndicator is not None and (
            self._is_wayland() or self._has_sni_host()
        ):
            self.indicator = AppIndicator.Indicator.new(
                "snow-desktop",
                "",
                AppIndicator.IndicatorCategory.APPLICATION_STATUS,
            )
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            self.indicator.set_icon_full(str(ICON_FILE), "Снег")
            self.indicator.set_title("Снег")
        elif not self._is_wayland() and hasattr(Gtk, "StatusIcon"):
            # X11 desktops without a StatusNotifier host (Openbox, i3,
            # XFCE with the old tray, ...) can still use an XEmbed tray icon.
            self.status_icon = Gtk.StatusIcon()
            self.status_icon.set_from_file(str(ICON_FILE))
            self.status_icon.set_tooltip_text("Снег")
            self.status_icon.connect("popup-menu", self._on_status_icon_popup)
            self.status_icon.connect("activate", self._on_status_icon_activate)
            self.status_icon.set_visible(True)
        else:
            print(
                "No system tray found. Snow will run; use snow-toggle or "
                "snow.py directly to control it.",
                file=sys.stderr,
            )

        with self._lock:
            actual = self.running()
            if actual and not self.state["enabled"]:
                self.state["enabled"] = True
            elif not actual and self.state["enabled"]:
                if not self.start():
                    self.state["enabled"] = False
                    self.notify("Не удалось запустить снег. Подробности в snow.log.")
            self._save_state()

        self._refresh_now()
        threading.Thread(target=self._sync_loop, name="snow-sync", daemon=True).start()

    def _sync_loop(self) -> None:
        while not self._stop.wait(2.0):
            if time.monotonic() - self._last_action < 3.0:
                continue
            changed = False
            with self._lock:
                actual = self.running()
                if actual != self.state["enabled"]:
                    self.state["enabled"] = actual
                    self._save_state()
                    changed = True
            if changed:
                self.refresh()

    def _quit_signal(self) -> bool:
        self.quit()
        return False


def main() -> int:
    tray_lock = acquire_tray_lock()
    if tray_lock is None:
        print("Snow tray is already running.", file=sys.stderr)
        return 0

    controller = SnowController()
    controller._tray_lock = tray_lock
    controller.boot()

    def on_signal(_signum, _frame):
        GLib.idle_add(controller.quit)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
