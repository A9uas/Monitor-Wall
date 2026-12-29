# Monitor-Wall---A-Linux-Tool-for-cursor-escaping-to-your-second-screen-
A vibe coded small Linux Mint Cinnamon tray app that stops your mouse from slipping onto the second monitor while gaming. Alt+Tab opens the wall, and a click on the main screen closes it again.

# Monitor Wall

Keeps the mouse on your main monitor on Linux Mint Cinnamon (X11).

## Install
    python3 monitorwall.py --install

Then open "Monitor Wall" from the menu.

## Use
- Alt+Tab removes the wall
- Clicking on the main screen puts it back
- `python3 ~/.local/bin/monitorwall.py --toggle` turns it on or off

## Limitations
- X11 only, not Wayland
- The wall sits 24 px inside the shared edge
- Assumes the main monitor is on the left or top
