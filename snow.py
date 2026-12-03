#!/usr/bin/env python3
"""Snowfall on a Linux desktop.

A transparent, click-through overlay for Wayland and X11.  On Wayland it
uses the wlr-layer-shell protocol when the compositor supports it
(Hyprland, Sway, river, labwc, KDE Plasma, ...).  On X11 it uses a
dock/desktop window, so it works with any EWMH-compatible window manager
that has a compositor.  If a Wayland compositor has no layer-shell support,
it falls back to a fullscreen transparent window.

GTK3 draws the flakes with Cairo; every flake is a pre-rendered sprite, so
even a few hundred of them stay cheap.

  ./snow.py                 # snow above windows
  ./snow.py --layer bottom  # snow on the wallpaper, behind windows
  ./snow.py --wind 0        # calm snowfall
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # noqa: E402
except (ValueError, ImportError):
    GtkLayerShell = None

try:
    from gi.repository import GLibUnix  # noqa: E402
except ImportError:  # very old GLib
    GLibUnix = None

TAU = math.tau
APP_NAME = "snow-desktop"


# --------------------------------------------------------------------------
# Sprites
# --------------------------------------------------------------------------

_SPRITES: dict[tuple[str, int, int], cairo.ImageSurface] = {}


def _make_sprite(kind: str, diameter: int, variant: int) -> cairo.ImageSurface:
    """Render one snowflake into a small ARGB surface (supersampled)."""
    d = max(1, diameter)
    pad = 2
    logical = d + pad * 2
    ss = 3  # supersampling factor
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, logical * ss, logical * ss)
    cr = cairo.Context(surf)
    cr.scale(ss, ss)
    cx = cy = logical / 2.0
    r = d / 2.0
    rng = random.Random(0xC0FFEE ^ (d << 8) ^ (variant << 3) ^ len(kind))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)

    if kind == "bokeh":
        # Soft out-of-focus disc with a faint rim, like a real lens bokeh.
        grad = cairo.RadialGradient(cx, cy, 0, cx, cy, max(r, 0.5))
        grad.add_color_stop_rgba(0.00, 1, 1, 1, 0.95)
        grad.add_color_stop_rgba(0.35, 1, 1, 1, 0.72)
        grad.add_color_stop_rgba(0.72, 1, 1, 1, 0.22)
        grad.add_color_stop_rgba(1.00, 1, 1, 1, 0.00)
        cr.set_source(grad)
        cr.arc(cx, cy, max(r, 0.5), 0, TAU)
        cr.fill()
        if d >= 9:
            cr.set_line_width(max(0.35, d * 0.03))
            cr.set_source_rgba(1, 1, 1, 0.22 + 0.08 * rng.random())
            cr.arc(cx, cy, r * 0.70, 0, TAU)
            cr.stroke()
    else:
        # Six-armed crystal: a soft glow, six spokes and tiny side branches.
        glow = cairo.RadialGradient(cx, cy, 0, cx, cy, max(r, 0.5))
        glow.add_color_stop_rgba(0.00, 1, 1, 1, 0.50)
        glow.add_color_stop_rgba(0.55, 1, 1, 1, 0.14)
        glow.add_color_stop_rgba(1.00, 1, 1, 1, 0.00)
        cr.set_source(glow)
        cr.arc(cx, cy, max(r, 0.5), 0, TAU)
        cr.fill()

        cr.set_source_rgba(1, 1, 1, 0.88)
        cr.set_line_width(max(0.55, d * 0.045))
        rot = rng.uniform(0, TAU)
        for i in range(6):
            a = rot + i * TAU / 6
            ca, sa = math.cos(a), math.sin(a)
            cr.move_to(cx + ca * r * 0.10, cy + sa * r * 0.10)
            cr.line_to(cx + ca * r * 0.94, cy + sa * r * 0.94)
            cr.stroke()
            if d >= 7:
                for frac in (0.42, 0.62, 0.80):
                    bx = cx + ca * r * frac
                    by = cy + sa * r * frac
                    blen = r * (0.26 - 0.10 * frac)
                    for da in (-0.62, 0.62):
                        cr.move_to(bx, by)
                        cr.line_to(
                            bx + math.cos(a + da) * blen,
                            by + math.sin(a + da) * blen,
                        )
                        cr.stroke()
        cr.set_source_rgba(1, 1, 1, 0.95)
        cr.arc(cx, cy, max(0.45, r * 0.13), 0, TAU)
        cr.fill()

    # Downsample for clean antialiasing.
    final = cairo.ImageSurface(cairo.FORMAT_ARGB32, logical, logical)
    fcr = cairo.Context(final)
    fcr.scale(1.0 / ss, 1.0 / ss)
    fcr.set_source_surface(surf, 0, 0)
    fcr.paint()
    final.flush()
    return final


def get_sprite(kind: str, diameter: int, variant: int) -> cairo.ImageSurface:
    key = (kind, diameter, variant)
    sprite = _SPRITES.get(key)
    if sprite is None:
        sprite = _make_sprite(kind, diameter, variant)
        _SPRITES[key] = sprite
    return sprite


# --------------------------------------------------------------------------
# Snow field
# --------------------------------------------------------------------------


@dataclass
class Flake:
    x: float
    y: float
    vy: float
    depth: float
    sway_amp: float
    sway_freq: float
    phase: float
    drift: float
    alpha: float
    twinkle: float
    sprite: cairo.ImageSurface
    sprite_w: int
    sprite_h: int


class SnowField:
    def __init__(self, width: int, height: int, args: argparse.Namespace, seed: int):
        self.width = max(1, width)
        self.height = max(1, height)
        self.args = args
        self.rng = random.Random(seed)
        self.time = 0.0
        self.wind = 0.0
        self.flakes: list[Flake] = []
        count = args.flakes or max(60, int(self.width * self.height / 10_000))
        count = max(20, min(3000, count))
        for _ in range(count):
            self.flakes.append(self._new_flake(initial=True))

    # -- flake factory ------------------------------------------------------

    def _new_flake(self, initial: bool) -> Flake:
        rng = self.rng
        # Depth: mostly distant flakes, a few big soft ones close to the lens.
        t = rng.random() ** 1.45
        diameter = 1.6 + 11.0 * t
        if t > 0.86 and rng.random() < 0.40:
            diameter *= 1.75  # foreground bokeh

        if 3.0 <= diameter <= 11.0 and rng.random() < 0.62:
            kind = "crystal"
            variants = 4
        else:
            kind = "bokeh"
            variants = 2
        d = max(1, int(round(diameter)))
        sprite = get_sprite(kind, d, rng.randrange(variants))

        alpha = (0.20 + 0.62 * t) * rng.uniform(0.72, 1.0)
        if kind == "bokeh" and d > 15:
            alpha *= 0.55

        vy = (16.0 + 118.0 * (t ** 1.35)) * rng.uniform(0.78, 1.22) * self.args.speed
        sway_amp = (2.0 + 24.0 * t) * rng.uniform(0.5, 1.5)
        sway_freq = rng.uniform(0.10, 0.48)
        drift = rng.uniform(-7.0, 7.0) * (0.25 + t)
        phase = rng.uniform(0, TAU)
        twinkle = rng.uniform(0.8, 3.0) if rng.random() < 0.18 else 0.0

        if initial:
            x = rng.uniform(-40, self.width + 40)
            y = rng.uniform(-self.height * 0.10, self.height)
        else:
            x = rng.uniform(-40, self.width + 40)
            y = -d - rng.uniform(0, self.height * 0.12)

        return Flake(
            x=x,
            y=y,
            vy=vy,
            depth=t,
            sway_amp=sway_amp,
            sway_freq=sway_freq,
            phase=phase,
            drift=drift,
            alpha=min(1.0, alpha),
            twinkle=twinkle,
            sprite=sprite,
            sprite_w=sprite.get_width(),
            sprite_h=sprite.get_height(),
        )

    # -- simulation ---------------------------------------------------------

    def _wind_at(self, t: float) -> float:
        # A slow, breathing gust instead of a constant wind.
        base = (
            9.0
            + 7.0 * math.sin(t * 0.13)
            + 4.5 * math.sin(t * 0.047 + 2.1)
            + 2.5 * math.sin(t * 0.61 + 0.7)
        )
        return base * self.args.wind

    def update(self, dt: float) -> None:
        self.time += dt
        wind = self._wind_at(self.time)
        w = self.width
        for f in self.flakes:
            f.phase += f.sway_freq * TAU * dt
            f.x += (wind * (0.25 + 0.85 * f.depth) + f.drift) * dt
            f.y += f.vy * dt

            margin = f.sprite_w * 0.5 + 12
            if f.x < -margin:
                f.x += w + margin * 2
            elif f.x > w + margin:
                f.x -= w + margin * 2

            if f.y - f.sprite_h * 0.5 > self.height + 8:
                f.x = self.rng.uniform(-40, w + 40)
                f.y = -f.sprite_h * 0.5 - self.rng.uniform(0, self.height * 0.10)

    def resize(self, width: int, height: int) -> None:
        width = max(1, width)
        height = max(1, height)
        if (width, height) == (self.width, self.height):
            return
        self.width, self.height = width, height
        for f in self.flakes:
            if f.x > width + 60:
                f.x = self.rng.uniform(-40, width + 40)
            if f.y > height + 20:
                f.y = self.rng.uniform(-height * 0.1, 0)

    # -- painting -----------------------------------------------------------

    def draw(self, cr: cairo.Context) -> None:
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.restore()

        cr.set_source_rgba(1, 1, 1, 1)
        for f in self.flakes:
            px = f.x + math.sin(f.phase) * f.sway_amp
            py = f.y
            alpha = f.alpha
            if f.twinkle:
                alpha *= 0.78 + 0.22 * math.sin(self.time * f.twinkle + f.phase)
            if alpha <= 0.01:
                continue
            sx = int(round(px - f.sprite_w / 2))
            sy = int(round(py - f.sprite_h / 2))
            cr.save()
            cr.rectangle(sx, sy, f.sprite_w, f.sprite_h)
            cr.clip()
            cr.set_source_surface(f.sprite, sx, sy)
            cr.paint_with_alpha(min(1.0, alpha))
            cr.restore()


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------


class SnowApp:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.windows: list[tuple[Gtk.Window, SnowField]] = []
        self.paused = False
        self.last_tick = time.monotonic()
        self._monitor_source = 0
        self.lock = acquire_lock()
        if self.lock is None:
            print("Snow is already falling.  (Another snow-desktop is running.)")
            raise SystemExit(0)

        self.display = Gdk.Display.get_default()
        if self.display is None:
            raise SystemExit("No graphical display found (are you in a graphical session?)")
        self.is_wayland = (self.display.get_name() or "").lower().startswith("wayland")
        self.layer_shell_supported = self._can_use_layer_shell()
        self.backend = self._select_backend(args.backend)

        self.layer = None
        if GtkLayerShell is not None:
            self.layer = {
                "overlay": GtkLayerShell.Layer.OVERLAY,
                "top": GtkLayerShell.Layer.TOP,
                "bottom": GtkLayerShell.Layer.BOTTOM,
            }[args.layer]

        self._pause_backend = (
            self._detect_pause_backend() if args.pause_fullscreen else "none"
        )

        if self.backend == "x11":
            screen = Gdk.Screen.get_default()
            if screen is not None and not screen.is_composited():
                print(
                    "Warning: no X11 compositor detected; transparent snow may "
                    "appear as a black rectangle. Start picom/compton or enable "
                    "your desktop's compositor.",
                    file=sys.stderr,
                )
        if self.backend == "window" and self.is_wayland:
            print(
                "Note: this Wayland compositor has no wlr-layer-shell support; "
                "using a fullscreen transparent window instead.  It may cover "
                "panels and cannot use the 'bottom' layer.",
                file=sys.stderr,
            )

        self.display.connect("monitor-added", self._on_monitors_changed)
        self.display.connect("monitor-removed", self._on_monitors_changed)
        self._build_windows()

        GLib.timeout_add(max(1, round(1000 / args.fps)), self._tick)
        if args.pause_fullscreen:
            GLib.timeout_add_seconds(2, self._check_pause)
        signal_add = GLibUnix.signal_add if GLibUnix else GLib.unix_signal_add
        signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._quit)
        signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._quit)

        total = sum(len(field.flakes) for _, field in self.windows)
        backend_label = {
            "layer": "Wayland layer-shell",
            "x11": "X11",
            "window": "fullscreen window",
        }[self.backend]
        print(
            f"❄  Snow is falling — {len(self.windows)} screen(s), {total} flakes, "
            f"backend '{backend_label}', layer '{args.layer}'.  Ctrl+C to stop.",
            flush=True,
        )

    # -- backend selection --------------------------------------------------

    def _can_use_layer_shell(self) -> bool:
        if not self.is_wayland or GtkLayerShell is None:
            return False
        try:
            return bool(GtkLayerShell.is_supported())
        except Exception:
            return False

    def _select_backend(self, requested: str) -> str:
        if requested == "x11":
            if self.is_wayland:
                raise SystemExit(
                    "--backend x11 requested, but GDK is using Wayland. "
                    "Run with GDK_BACKEND=x11 in an X11 session."
                )
            return "x11"
        if requested == "layer":
            if not self._can_use_layer_shell():
                raise SystemExit(
                    "--backend layer requested, but GtkLayerShell is not "
                    "available on this compositor."
                )
            return "layer"
        if requested == "window":
            return "window"
        if self.is_wayland:
            return "layer" if self._can_use_layer_shell() else "window"
        return "x11"

    # -- setup --------------------------------------------------------------

    def _build_windows(self) -> None:
        display = self.display
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            monitor.connect("invalidate", self._on_monitors_changed)
            geom = monitor.get_geometry()
            seed = self.args.seed + index * 7919
            field = SnowField(geom.width, geom.height, self.args, seed)

            if self.backend == "layer":
                win = self._build_layer_window(monitor, field)
            elif self.backend == "x11":
                win = self._build_x11_window(index, monitor, geom, field)
            else:
                win = self._build_window_backend(index, monitor, field)

            win.show_all()
            if self.paused:
                win.hide()
            self.windows.append((win, field))

    def _make_window(self, field: SnowField) -> Gtk.Window:
        win = Gtk.Window()
        win.set_title("Snow Desktop")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_accept_focus(False)
        win.set_focus_on_map(False)
        win.set_app_paintable(True)
        win.set_can_focus(False)

        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)

        win.connect("draw", self._on_draw, field)
        win.connect("realize", self._on_realize)
        win.connect("map", self._on_map)
        win.connect("screen-changed", self._on_screen_changed)
        return win

    def _build_layer_window(self, monitor: Gdk.Monitor, field: SnowField) -> Gtk.Window:
        if GtkLayerShell is None or self.layer is None:
            raise SystemExit("GtkLayerShell is not available")
        win = self._make_window(field)
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_monitor(win, monitor)
        GtkLayerShell.set_layer(win, self.layer)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(win, edge, True)
        GtkLayerShell.set_exclusive_zone(win, -1)
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)
        if hasattr(GtkLayerShell, "set_namespace"):
            GtkLayerShell.set_namespace(win, APP_NAME)
        return win

    def _build_x11_window(
        self, index: int, monitor: Gdk.Monitor, geom: Gdk.Rectangle, field: SnowField
    ) -> Gtk.Window:
        win = self._make_window(field)
        win.set_gravity(Gdk.Gravity.NORTH_WEST)
        win.set_default_size(max(1, geom.width), max(1, geom.height))
        win.move(geom.x, geom.y)

        if self.args.layer == "bottom":
            # Desktop windows sit above the root/wallpaper but below normal
            # windows on every EWMH-compatible window manager.
            win.set_type_hint(Gdk.WindowTypeHint.DESKTOP)
            win.set_keep_below(True)
        else:
            # DOCK windows are unfocused, undecorated and normally kept above
            # normal windows.  We deliberately set no struts.
            win.set_type_hint(Gdk.WindowTypeHint.DOCK)
            win.set_keep_above(True)
        return win

    def _build_window_backend(
        self, index: int, monitor: Gdk.Monitor, field: SnowField
    ) -> Gtk.Window:
        # Wayland without wlr-layer-shell (for example GNOME/Mutter): the only
        # portable way to cover the desktop is a fullscreen toplevel.
        win = self._make_window(field)
        win.set_type_hint(Gdk.WindowTypeHint.NORMAL)
        geom = monitor.get_geometry()
        win.set_default_size(max(1, geom.width), max(1, geom.height))
        win.move(geom.x, geom.y)
        win.set_resizable(True)
        screen = win.get_screen()
        try:
            win.fullscreen_on_monitor(screen, index)
        except Exception:
            win.fullscreen()
        return win

    def _on_monitors_changed(self, *_args) -> None:
        # Monitors appear/disappear (docks, KVM switches, lid close): debounce
        # the storm of signals and rebuild the surfaces on the new layout.
        if self._monitor_source:
            GLib.source_remove(self._monitor_source)
        self._monitor_source = GLib.timeout_add(400, self._rebuild_windows)

    def _rebuild_windows(self) -> bool:
        self._monitor_source = 0
        for win, _field in self.windows:
            win.destroy()
        self.windows.clear()
        self._build_windows()
        return False

    def _on_screen_changed(self, widget: Gtk.Window, old_screen) -> None:
        screen = widget.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            widget.set_visual(visual)

    def _apply_click_through(self, widget: Gtk.Window) -> None:
        gdk_window = widget.get_window()
        if gdk_window is None:
            return
        # set_pass_through is the Wayland-friendly switch; the explicit empty
        # input region is what makes X11 windows ignore the pointer.
        if self.is_wayland:
            try:
                gdk_window.set_pass_through(True)
            except Exception:
                pass
        try:
            gdk_window.input_shape_combine_region(cairo.Region(), 0, 0)
        except Exception:
            pass

    def _on_realize(self, widget: Gtk.Window) -> None:
        self._apply_click_through(widget)

    def _on_map(self, widget: Gtk.Window) -> None:
        self._apply_click_through(widget)

    def _on_draw(self, widget: Gtk.Window, cr: cairo.Context, field: SnowField) -> bool:
        field.resize(widget.get_allocated_width(), widget.get_allocated_height())
        field.draw(cr)
        return False

    # -- main loop ----------------------------------------------------------

    def _tick(self) -> bool:
        now = time.monotonic()
        dt = min(0.10, now - self.last_tick)
        self.last_tick = now
        if not self.paused:
            for _, field in self.windows:
                field.update(dt)
            for win, _ in self.windows:
                win.queue_draw()
        return True

    def _detect_pause_backend(self) -> str:
        # The GDK display type is authoritative.  A Hyprland environment can
        # still be inherited when an app is forced onto XWayland/X11.
        if not self.is_wayland:
            return "x11"

        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        if (
            os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
            or "hyprland" in desktop
        ) and shutil.which("hyprctl"):
            return "hyprland"
        if (os.environ.get("SWAYSOCK") or "sway" in desktop) and shutil.which("swaymsg"):
            return "sway"
        return "none"

    def _pause_hyprland(self) -> bool:
        result = subprocess.run(
            ["hyprctl", "-j", "monitors"],
            capture_output=True,
            text=True,
            timeout=0.4,
        )
        monitors = json.loads(result.stdout) if result.stdout.strip() else []
        if monitors and not any(m.get("dpmsStatus", True) for m in monitors):
            return True

        result = subprocess.run(
            ["hyprctl", "-j", "activewindow"],
            capture_output=True,
            text=True,
            timeout=0.4,
        )
        active = json.loads(result.stdout) if result.stdout.strip() else {}
        return int(active.get("fullscreen", 0) or 0) >= 2

    def _pause_sway(self) -> bool:
        result = subprocess.run(
            ["swaymsg", "-t", "get_tree"],
            capture_output=True,
            text=True,
            timeout=0.6,
        )
        tree = json.loads(result.stdout) if result.stdout.strip() else {}

        def focused(node):
            if node.get("focused"):
                return node
            for child in list(node.get("nodes", [])) + list(
                node.get("floating_nodes", [])
            ):
                found = focused(child)
                if found is not None:
                    return found
            return None

        active = focused(tree)
        if active and int(active.get("fullscreen_mode", 0) or 0) > 0:
            return True

        result = subprocess.run(
            ["swaymsg", "-t", "get_outputs"],
            capture_output=True,
            text=True,
            timeout=0.6,
        )
        outputs = json.loads(result.stdout) if result.stdout.strip() else []
        return any(o.get("dpms") is False for o in outputs)

    def _pause_x11(self) -> bool:
        # DPMS: xset is part of every normal X11 installation.
        try:
            result = subprocess.run(
                ["xset", "q"], capture_output=True, text=True, timeout=0.4
            )
            if "Monitor is Off" in result.stdout:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

        # EWMH fullscreen detection.  Prefer python-xlib (no extra process),
        # fall back to xprop for minimal systems.
        try:
            from Xlib import display as xdisplay, X

            display = xdisplay.Display()
            try:
                root = display.screen().root
                active = root.get_full_property(
                    display.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType
                )
                if active and len(active.value):
                    win_id = int(active.value[0])
                    if win_id:
                        win = display.create_resource_object("window", win_id)
                        state = win.get_full_property(
                            display.intern_atom("_NET_WM_STATE"), X.AnyPropertyType
                        )
                        if state and display.intern_atom(
                            "_NET_WM_STATE_FULLSCREEN"
                        ) in state.value:
                            return True
            finally:
                display.close()
        except Exception:
            pass

        try:
            result = subprocess.run(
                ["xprop", "-root", "_NET_ACTIVE_WINDOW"],
                capture_output=True,
                text=True,
                timeout=0.4,
            )
            match = re.search(r"0x[0-9a-fA-F]+", result.stdout)
            if match:
                result = subprocess.run(
                    ["xprop", "-id", match.group(0), "_NET_WM_STATE"],
                    capture_output=True,
                    text=True,
                    timeout=0.4,
                )
                if "_NET_WM_STATE_FULLSCREEN" in result.stdout:
                    return True
        except (OSError, subprocess.SubprocessError):
            pass
        return False

    def _check_pause(self) -> bool:
        should_pause = False
        try:
            if self._pause_backend == "hyprland":
                should_pause = self._pause_hyprland()
            elif self._pause_backend == "sway":
                should_pause = self._pause_sway()
            elif self._pause_backend == "x11":
                should_pause = self._pause_x11()
        except Exception:
            # Compositor-specific tools can disappear or change format;
            # never let pause detection take the snowfall down.
            should_pause = False

        if should_pause != self.paused:
            self.paused = should_pause
            for win, _ in self.windows:
                if should_pause:
                    win.hide()
                else:
                    win.show_all()
                    self._apply_click_through(win)
                    win.queue_draw()
            if not should_pause:
                self.last_tick = time.monotonic()
        return True

    def _quit(self) -> bool:
        Gtk.main_quit()
        return False


def acquire_lock():
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    path = os.path.join(runtime, f"{APP_NAME}-{os.getuid()}.lock")
    try:
        lock = open(path, "w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock.write(str(os.getpid()))
        lock.flush()
        return lock
    except OSError:
        return None


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Let it snow on your Linux desktop.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--layer",
        choices=("overlay", "top", "bottom"),
        default="overlay",
        help="overlay/top: above windows; bottom: on the wallpaper, behind windows",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "layer", "x11", "window"),
        default="auto",
        help="force a backend (auto detects Wayland layer-shell, X11, or a Wayland fullscreen window)",
    )
    parser.add_argument(
        "--flakes",
        type=int,
        default=0,
        help="flakes per monitor (0 = automatic, scaled to resolution)",
    )
    parser.add_argument(
        "--wind",
        type=float,
        default=1.0,
        help="wind multiplier (0 = calm, negative = blow the other way)",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="fall-speed multiplier (0.2-4.0)",
    )
    parser.add_argument("--fps", type=int, default=60, help="frame rate (10-144)")
    parser.add_argument(
        "--no-pause-fullscreen",
        dest="pause_fullscreen",
        action="store_false",
        help="keep snowing over fullscreen windows",
    )
    parser.add_argument("--seed", type=int, default=20261203, help="random seed")
    args = parser.parse_args(argv)
    args.fps = max(10, min(144, args.fps))
    args.flakes = max(0, min(3000, args.flakes))
    args.speed = max(0.2, min(4.0, args.speed))
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    GLib.set_prgname(APP_NAME)
    GLib.set_application_name("Snow Desktop")
    SnowApp(args)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
