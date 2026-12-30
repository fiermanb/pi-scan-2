# Raspberry Pi appliance deployment

These files install the Python 3.13 rewrite on a scanner, independently of the legacy image
builder. `INSTALL.md` holds the steps; this document explains what they set up and why, for
whoever maintains a scanner or adapts the deployment. The deployment was run on Raspberry Pi
OS in an emulated Raspberry Pi with simulated cameras. It has not yet been qualified on a
physical Raspberry Pi or on the supported physical cameras.

| File | Installed as |
| --- | --- |
| `pi-scan.desktop` | `~/.local/share/applications/pi-scan.desktop`, with a link in `~/.config/autostart` |
| `pi-scan.env` | `/etc/default/pi-scan` |
| `99-pi-scan.rules` | `/etc/udev/rules.d/99-pi-scan.rules` |

## Installer

    sudo sh deploy/install.sh

The scanner account defaults to whoever invoked `sudo`, since Raspberry Pi OS has created no
default `pi` account since April 2022. Pass a name to override it. The account must be the one
that uses the desktop, and it must not be root.

Running the installer again is safe. It force-reinstalls the application, so a rebuilt tree
replaces the code on the scanner even when the version has not changed, and it keeps an
existing `/etc/default/pi-scan`. Close Pi Scan first. The installer removes a system service
named `pi-scan.service` that an earlier installation may have left, because it would start a
second Pi Scan beside the one of the desktop.

The account joins the groups `pi-scan` for the cameras, `gpio` for the pedal, and `plugdev`.
Groups apply from the next login on, hence the restart after the installation. The virtual
environment in `/opt/pi-scan/venv` belongs to the account, because Pi Scan itself installs an
update that the scan disk carries.

## Start from the desktop session

Pi Scan runs as an ordinary program of the desktop session of the scanner account. The reason
is the scan disk. UDisks lets a program of the active local session mount and power off a
removable disk without a password. For a program outside that session, such as a system
service or one started over SSH, it asks for the password of an administrator. Pi Scan passes
`--no-user-interaction`, so ejecting then fails with a message rather than blocking on a
prompt. Do not solve that with a blanket passwordless mount or power-off rule, or by running
Pi Scan as root.

The desktop entry reads `/etc/default/pi-scan` with the shell, exports the settings, asks Kivy
for the whole screen, and starts `pi-scan-ui --hardware`. It serves the menu (Graphics > Pi
Scan) and, through the link in `~/.config/autostart`, the start at login. The scanner
therefore needs automatic login to the desktop. Raspberry Pi OS does that for the account that
was entered in Raspberry Pi Imager, and `raspi-config` changes it under System Options. Pi Scan
stays open between two books. The button Close Pi Scan on the screen after Done, or the key
Esc, leads back to the desktop, and the menu starts it again.

To check the rights of the account, run these commands in a terminal on the desktop. None of
them may ask for a password:

    chdkptp -r -elist
    gphoto2 --auto-detect
    lsblk --json
    udisksctl mount --block-device /dev/YOUR_TEST_PARTITION
    udisksctl unmount --block-device /dev/YOUR_TEST_PARTITION
    udisksctl power-off --block-device /dev/YOUR_TEST_PARTITION

## Cameras

`99-pi-scan.rules` gives the group `pi-scan` access to Canon cameras and to every camera that
libgphoto2 recognizes. A desktop may open a camera as well, to import its photographs, and
`chdkptp` then cannot reach it. The rule `99-ptp-canon-disable-gphoto.rules` that comes with
`chdkptp` hides Canon cameras from that import, and `INSTALL.md` installs it. Where the
desktop still holds a camera, stop the import itself and reconnect the cameras:

    systemctl --user mask --now gvfs-gphoto2-volume-monitor.service \
        gvfs-mtp-volume-monitor.service

The gPhoto2 backend for other cameras is optional. A missing `gphoto2` produces a hardware
warning.

## Input

Set `PI_SCAN_INPUT` in `/etc/default/pi-scan` to `mouse` or `touch`. Pi Scan 1.5 made this
choice by shipping two disk images whose Kivy configurations differed, and described the mouse
variant as incompatible with touch; the same exclusivity applies here.

A desktop passes each touch to the window as a mouse click. With `touch`, that is the only way
in which Kivy receives it: a provider that also read the touchscreen would deliver the same
touch a second time, and every button would act twice. `mouse` names `provider=hidinput`
explicitly, because Kivy only adds it when it finds `/opt/vc/include/bcm_host.h`, which 64-bit
Raspberry Pi OS does not have.

## Display server

Pi Scan selects one of two display profiles before its window is created. `PI_SCAN_DISPLAY` in
`/etc/default/pi-scan` chooses, and `--display` overrides it:

- `x11`, the default, opens an X11 window. It serves an X11 session and, through Xwayland, a
  Wayland session such as `labwc`, which current Raspberry Pi OS releases start and which the
  Raspberry Pi 5 ships with.
- `wayland` asks SDL2 for a Wayland window first and for an X11 window second. The SDL2 library
  inside the Kivy 2.3 package for 64-bit ARM has no Wayland support, so on a Raspberry Pi this
  gives the same X11 window.
- `auto` follows `XDG_SESSION_TYPE` and falls back to `x11`.

Each profile fills in the conventional default for a variable the session did not provide, sets
`SDL_VIDEODRIVER` so SDL2 does not guess its backend, and refuses to start with a named
variable rather than letting Kivy fail obscurely.

Both desktops of Raspberry Pi OS were run in the emulated Raspberry Pi: `labwc` and the X11
session. The full-screen window, the keyboard, touch, scanning, focus checking, ejection and an
update from the scan disk behaved the same in both. The X11 session is therefore a choice, not
a requirement:

    sudo raspi-config nonint do_wayland W1 &&
    sudo raspi-config nonint do_vnc 1 &&
    sudo cp /usr/share/raspi-config/10-blanking.conf /etc/X11/xorg.conf.d/ &&
    sudo reboot

The second command switches off the VNC server, whose start window takes the keyboard away from
Pi Scan in that session. The third keeps the screen from going dark there; the blanking setting
of `raspi-config` itself only reaches the desktop that is running.

An emulated computer does not stand in for the hardware. The graphics of a physical Raspberry
Pi, the Raspberry Pi 5 included, a real touchscreen and the GPIO pedal are untested, so keep
the legacy appliance available until they have been qualified.

## Messages and logs

- `debug/error.log` and `debug/events.jsonl` on the scan disk hold the events of the scanner.
- `~/.kivy/logs` holds the log of the window, one file for each start.
- A wrong setting ends Pi Scan before its window opens. To see the message, start Pi Scan from
  a terminal on the desktop:

      gio launch ~/.local/share/applications/pi-scan.desktop
