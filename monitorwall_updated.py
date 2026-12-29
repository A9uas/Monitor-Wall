#!/usr/bin/env python3
"""Monitor Wall: stops the mouse crossing between monitors (Cinnamon on X11).

  python3 monitorwall.py --install   add to menu + start at login
  monitorwall.py --toggle            wall on/off (bind this to a hotkey)
  monitorwall.py --quit
"""
import ctypes as C
import json
import os
import shutil
import sys

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("XApp", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, XApp

APP_ID = "org.local.monitorwall"
SIDES = ("up", "down", "left", "right")
CONFIG = os.path.expanduser("~/.config/monitorwall.json")
INSETS = {side: 16 for side in SIDES}  # pixels from the border
ON = {side: side == "right" for side in SIDES}  # which walls are switched on
try:
    with open(CONFIG) as f:
        saved = json.load(f)
    INSETS.update({k: max(1, min(24, int(saved[k])))
                   for k in INSETS if k in saved})
    ON.update({k: bool(v) for k, v in saved.get("on", {}).items() if k in ON})
except (OSError, ValueError, TypeError, AttributeError):
    pass


class Barriers:
    """X server pointer barriers. They vanish automatically if the app dies."""

    def __init__(self):
        self.x = C.CDLL("libX11.so.6")
        self.fx = C.CDLL("libXfixes.so.3")
        self.x.XOpenDisplay.restype = C.c_void_p
        self.x.XOpenDisplay.argtypes = [C.c_char_p]
        self.x.XDefaultRootWindow.restype = C.c_ulong
        self.x.XDefaultRootWindow.argtypes = [C.c_void_p]
        self.x.XSync.argtypes = [C.c_void_p, C.c_int]
        self.fx.XFixesQueryVersion.argtypes = [
            C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_int)]
        self.fx.XFixesCreatePointerBarrier.restype = C.c_ulong
        self.fx.XFixesCreatePointerBarrier.argtypes = (
            [C.c_void_p, C.c_ulong] + [C.c_int] * 6 + [C.c_void_p])
        self.fx.XFixesDestroyPointerBarrier.argtypes = [C.c_void_p, C.c_ulong]

        self.dpy = self.x.XOpenDisplay(None)
        if not self.dpy:
            sys.exit("Cannot open X display.")
        major, minor = C.c_int(), C.c_int()
        self.fx.XFixesQueryVersion(self.dpy, C.byref(major), C.byref(minor))
        if major.value < 5:
            sys.exit("X server is too old for pointer barriers.")
        self.root = self.x.XDefaultRootWindow(self.dpy)
        self.active = []

    def alt_tab_down(self):
        """Read the key state directly: Cinnamon keeps Alt+Tab to itself."""
        self.x.XKeysymToKeycode.argtypes = [C.c_void_p, C.c_ulong]
        self.x.XKeysymToKeycode.restype = C.c_ubyte
        keys = C.create_string_buffer(32)
        self.x.XQueryKeymap(C.c_void_p(self.dpy), keys)

        def down(keysym):
            code = self.x.XKeysymToKeycode(self.dpy, keysym)
            return bool(code and keys.raw[code // 8] & (1 << (code % 8)))

        return down(0xff09) and (down(0xffe9) or down(0xffea))

    def clear(self):
        for barrier in self.active:
            self.fx.XFixesDestroyPointerBarrier(self.dpy, barrier)
        self.active = []
        self.x.XSync(self.dpy, 0)

    def build(self, lines):
        self.clear()
        for line in lines:
            # line ends with the direction allowed through; 0 = all pointers
            self.active.append(self.fx.XFixesCreatePointerBarrier(
                self.dpy, self.root, *line, 0, None))
        self.x.XSync(self.dpy, 0)


def main_rect():
    display = Gdk.Display.get_default()
    main = display.get_primary_monitor() or display.get_monitor(0)
    return monitor_rect(main)


def monitor_rect(monitor):
    g, s = monitor.get_geometry(), monitor.get_scale_factor()
    return (g.x * s, g.y * s, (g.x + g.width) * s, (g.y + g.height) * s)


def wall_lines():
    """One wall per enabled side of the main monitor.

    The fifth number lets the mouse move back inward, so it never gets stuck.
    """
    left, top, right, bottom = main_rect()
    x1, x2 = left + INSETS["left"], right - INSETS["right"]
    y1, y2 = top + INSETS["up"], bottom - INSETS["down"]
    walls = {"up": (left, y1, right, y1, 2),       # may pass moving down
             "down": (left, y2, right, y2, 8),     # may pass moving up
             "left": (x1, top, x1, bottom, 1),     # may pass moving right
             "right": (x2, top, x2, bottom, 4)}    # may pass moving left
    return [walls[side] for side in SIDES if ON[side]]


def pointer_home():
    """True if the pointer is on the main monitor, inside all enabled walls."""
    display = Gdk.Display.get_default()
    main = display.get_primary_monitor() or display.get_monitor(0)
    left, top, right, bottom = main_rect()
    _, x, y = display.get_default_seat().get_pointer().get_position()
    x, y = x * main.get_scale_factor(), y * main.get_scale_factor()
    gap = {side: INSETS[side] if ON[side] else 0 for side in SIDES}
    return (left + gap["left"] <= x < right - gap["right"]
            and top + gap["up"] <= y < bottom - gap["down"])


def mouse_button_down():
    pointer = Gdk.Display.get_default().get_default_seat().get_pointer()
    root = Gdk.Screen.get_default().get_root_window()
    mask = root.get_device_position(pointer)[3]
    return bool(mask & (Gdk.ModifierType.BUTTON1_MASK
                        | Gdk.ModifierType.BUTTON2_MASK
                        | Gdk.ModifierType.BUTTON3_MASK))


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.enabled = True
        self.icon = None
        self.released = False  # opened by Alt+Tab
        self.was_down = False
        self.window = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.barriers = Barriers()
        self.icon = XApp.StatusIcon()
        self.icon.set_name("monitorwall")

        menu = Gtk.Menu()
        self.check = Gtk.CheckMenuItem(label="Wall enabled", active=True)
        self.check.connect("toggled", self.on_toggled)
        settings_item = Gtk.MenuItem(label="Settings…")
        settings_item.connect("activate", lambda _: self.show_settings())
        menu.append(settings_item)
        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda _: self.quit())
        menu.append(self.check)
        menu.append(quit_item)
        menu.show_all()
        self.icon.set_primary_menu(menu)
        self.icon.set_secondary_menu(menu)

        screen = Gdk.Screen.get_default()
        screen.connect("monitors-changed", self.on_layout_change)
        screen.connect("size-changed", self.on_layout_change)
        self.apply()
        GLib.timeout_add(30, self.watch)
        self.hold()

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        if "--quit" in args:
            self.quit()
        elif "--toggle" in args and command_line.get_is_remote():
            self.check.set_active(not self.enabled)
        elif command_line.get_is_remote():  # opened again from the menu
            self.show_settings()
        return 0

    def on_toggled(self, item):
        self.enabled = item.get_active()
        self.released = False
        self.apply()

    def show_settings(self):
        if self.window:
            self.window.present()
            return
        self.window = Gtk.Window(title="Monitor Wall", border_width=16)
        self.window.set_default_size(420, -1)
        grid = Gtk.Grid(row_spacing=12, column_spacing=12)
        grid.attach(Gtk.Label(label="Walls: pixels from the border"), 0, 0, 2, 1)
        for row, side in enumerate(SIDES, 1):
            toggle = Gtk.CheckButton(label=side.title(), active=ON[side])
            scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL, 1, 24, 1)
            scale.set_digits(0)
            scale.set_value(INSETS[side])
            scale.set_hexpand(True)
            scale.set_sensitive(ON[side])
            toggle.connect("toggled", self.on_side_toggled, side, scale)
            scale.connect("value-changed", self.on_slider, side)
            grid.attach(toggle, 0, row, 1, 1)
            grid.attach(scale, 1, row, 1, 1)
        self.status = Gtk.Label()
        grid.attach(self.status, 0, 5, 2, 1)
        self.window.add(grid)
        self.window.connect("destroy", self.on_settings_closed)
        self.window.show_all()
        self.apply()

    def on_settings_closed(self, _):
        self.window = None

    def on_slider(self, scale, side):
        INSETS[side] = int(scale.get_value())
        self.save()

    def on_side_toggled(self, toggle, side, scale):
        ON[side] = toggle.get_active()
        scale.set_sensitive(ON[side])
        self.save()

    def save(self):
        try:
            os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
            with open(CONFIG, "w") as f:
                json.dump({**INSETS, "on": ON}, f)
        except OSError as error:
            print(f"Could not save settings: {error}", file=sys.stderr)
        self.apply()

    def watch(self):
        down = mouse_button_down()
        clicked, self.was_down = down and not self.was_down, down
        if not self.enabled:
            return True
        if not self.released:
            if self.barriers.alt_tab_down():
                self.released = True
                self.apply()
        elif clicked and pointer_home():
            self.released = False
            self.apply()
        return True

    def on_layout_change(self, *_):
        GLib.timeout_add(500, self.apply)  # let the new layout settle

    def apply(self):
        closed = self.enabled and not self.released
        lines = wall_lines() if closed else []
        self.barriers.build(lines)
        if self.window:
            active = ", ".join(side.title() for side in SIDES if ON[side])
            self.status.set_text(
                "Walls are paused or disabled" if not closed
                else f"Active: {active or 'none'}")
        self.icon.set_icon_name(
            "changes-prevent-symbolic" if closed
            else "changes-allow-symbolic")
        self.icon.set_tooltip_text(
            f"Monitor Wall: ON ({len(lines)} wall(s))"
            if closed else "Monitor Wall: open until you click the main screen"
            if self.enabled else "Monitor Wall: OFF")
        return False


def install():
    home = os.path.expanduser("~")
    target = os.path.join(home, ".local/bin/monitorwall.py")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.realpath(__file__) != os.path.realpath(target):
        shutil.copy(__file__, target)
    os.chmod(target, 0o755)
    entry = ("[Desktop Entry]\nType=Application\nName=Monitor Wall\n"
             f"Exec=python3 \"{target}\"\nIcon=changes-prevent\n"
             "Categories=Utility;\n")
    for folder in (".local/share/applications", ".config/autostart"):
        path = os.path.join(home, folder)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "monitorwall.desktop"), "w") as f:
            f.write(entry)
    print("Installed. Open 'Monitor Wall' from the menu.")
    print(f"Hotkey command: python3 {target} --toggle")


if __name__ == "__main__":
    if "--install" in sys.argv:
        install()
    elif os.environ.get("XDG_SESSION_TYPE") == "wayland":
        sys.exit("This needs the normal (X11) Cinnamon session, not Wayland.")
    else:
        sys.exit(App().run(sys.argv))
