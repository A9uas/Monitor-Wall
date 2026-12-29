#!/usr/bin/env python3
"""Monitor Wall: stops the mouse crossing between monitors (Cinnamon on X11).

  python3 monitorwall.py --install   add to menu + start at login
  monitorwall.py --toggle            wall on/off (bind this to a hotkey)
  monitorwall.py --quit
"""
import ctypes as C
import os
import shutil
import sys

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("XApp", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, XApp

APP_ID = "org.local.monitorwall"
INSET = 24  # pixels kept free so the cursor image does not spill over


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
            # directions=0 blocks both ways; 0 devices means all pointers
            self.active.append(self.fx.XFixesCreatePointerBarrier(
                self.dpy, self.root, *line, 0, 0, None))
        self.x.XSync(self.dpy, 0)


def shared_edges():
    """Return (x1, y1, x2, y2) for every edge where two monitors touch."""
    display = Gdk.Display.get_default()
    rects = []
    for i in range(display.get_n_monitors()):
        monitor = display.get_monitor(i)
        g, s = monitor.get_geometry(), monitor.get_scale_factor()
        rects.append((g.x * s, g.y * s, (g.x + g.width) * s,
                      (g.y + g.height) * s))
    lines = []
    for left, top, right, bottom in rects:
        for l2, t2, r2, b2 in rects:
            if right == l2:  # side by side
                a, b = max(top, t2), min(bottom, b2)
                if a < b:
                    lines.append((right - INSET, a, right - INSET, b))
            if bottom == t2:  # stacked
                a, b = max(left, l2), min(right, r2)
                if a < b:
                    lines.append((a, bottom - INSET, b, bottom - INSET))
    return lines


def pointer_home(lines):
    """True if the pointer is on the main monitor, on the inner side of the wall."""
    display = Gdk.Display.get_default()
    main = display.get_primary_monitor() or display.get_monitor(0)
    g, s = main.get_geometry(), main.get_scale_factor()
    left, top = g.x * s, g.y * s
    right, bottom = left + g.width * s, top + g.height * s
    _, x, y = display.get_default_seat().get_pointer().get_position()
    x, y = x * s, y * s
    if not (left <= x < right and top <= y < bottom):
        return False
    for x1, y1, x2, y2 in lines:
        if x1 == x2 and left < x1 < right and x >= x1:
            return False
        if y1 == y2 and top < y1 < bottom and y >= y1:
            return False
    return True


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

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.barriers = Barriers()
        self.icon = XApp.StatusIcon()
        self.icon.set_name("monitorwall")

        menu = Gtk.Menu()
        self.check = Gtk.CheckMenuItem(label="Wall enabled", active=True)
        self.check.connect("toggled", self.on_toggled)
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
        return 0

    def on_toggled(self, item):
        self.enabled = item.get_active()
        self.released = False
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
        elif clicked and pointer_home(shared_edges()):
            self.released = False
            self.apply()
        return True

    def on_layout_change(self, *_):
        GLib.timeout_add(500, self.apply)  # let the new layout settle

    def apply(self):
        closed = self.enabled and not self.released
        lines = shared_edges() if closed else []
        self.barriers.build(lines)
        self.icon.set_icon_name(
            "changes-prevent-symbolic" if closed
            else "changes-allow-symbolic")
        self.icon.set_tooltip_text(
            f"Monitor Wall: ON ({len(lines)} edge(s) blocked)"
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
