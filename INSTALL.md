# Installing Pi Scan 2

This document takes you from an empty SD card to a running scanner. For what the
installer sets up and why, see `deploy/README.md`. For what changes when you
come from Pi Scan 1.5, see `MIGRATION.md`.

The steps for the Raspberry Pi were run from beginning to end on the Raspberry
Pi OS release of 24 December 2026, in an emulated Raspberry Pi with simulated
cameras. On a Raspberry Pi 5 with two Canon IXUS 160 cameras, only the start, the
search for the cameras, focusing and single photographs have been tried.
Physical qualification has not been performed: complete books, GPIO and other
hardware are untested. Keep the 1.5 appliance available on
production scanners until it has been qualified. `RELEASE_CHECKLIST.md` records
that boundary.

## What you need

- A Raspberry Pi that runs the 64-bit Raspberry Pi OS, with a screen and a
  keyboard, a mouse or a touchscreen. It needs the internet only during the
  installation.
- An SD card of at least 16 GB. Everything on it is erased.
- Two cameras, prepared as described in `CAMERAS.md`, with their USB cables.
- One USB stick or card reader for the scans. Pi Scan requires exactly one
  removable USB volume and will not touch a volume that carries the system.
- The source distribution of this release, `pi_scan-2.3.12.tar.gz`.

On a development machine you need only Python 3.13; the simulator runs without
any camera, GPIO, or removable media.

## Which artifact to use

- **Source distribution** (`pi_scan-2.3.12.tar.gz`) for the scanner. It carries
  `deploy/` and `pyproject.toml`, which the installer needs in order to pull the
  `ui` and `hardware` extras.
- **Wheel** (`pi_scan-2.3.12-py3-none-any.whl`) for a machine that only needs the
  simulator, or for the in-field update path described below.
- **Git checkout** for development.

Build both artifacts from a checkout with:

    python -m build

## Installing on a Raspberry Pi

### 1. Write the SD card

In Raspberry Pi Imager choose your model, then **Raspberry Pi OS (64-bit)**,
then the SD card. Enter these settings before writing:

- Hostname: `piscan`.
- User name and password: the commands below use the name `pi`. Any other name
  will do, except `scanner`, which is a group of the system.
- The wireless network, if the Raspberry Pi has no network cable.
- SSH: on, with password authentication.

### 2. Start the Raspberry Pi

Put the card in the Raspberry Pi, connect the screen, and switch it on. The
first start takes a few minutes and ends with the desktop.

### 3. Copy the archive and log in

On the computer that holds the archive, in the folder of the archive:

    scp pi_scan-2.3.12.tar.gz pi@piscan.local:
    ssh pi@piscan.local

If the name `piscan.local` is not found, use the network address of the
Raspberry Pi instead.

### 4. Install

Paste this block as a whole into the SSH session. It asks for the password of
the account, and each command runs only when the one before it has succeeded:

    sudo apt update &&
    sudo apt full-upgrade -y &&
    sudo apt install -y libusb-0.1-4 libturbojpeg0 &&
    sudo raspi-config nonint do_blanking 1 &&
    wget -O chdkptp.zip "https://app.assembla.com/spaces/bFfcHmwmKr4i4TeJe5cbLr/documents/aX1wo6-LGr76vmbHRh30T_/download/aX1wo6-LGr76vmbHRh30T_" &&
    echo "ae124d83c1f4a47711d55309f35f17e8bdf067ddf8b42370140bf3a53ae41544  chdkptp.zip" | sha256sum -c &&
    sudo unzip -q -o chdkptp.zip -d /opt &&
    sudo ln -sfn /opt/chdkptp-r1528/chdkptp.sh /usr/local/bin/chdkptp &&
    sudo cp /opt/chdkptp-r1528/udev/99-ptp-canon-disable-gphoto.rules /etc/udev/rules.d/ &&
    tar -xzf pi_scan-2.3.12.tar.gz &&
    cd pi_scan-2.3.12 &&
    sudo sh deploy/install.sh

It updates the system, switches off the blanking of the screen, installs
`chdkptp`, the program that talks to the cameras, keeps the desktop from
importing photographs from a Canon camera, and runs the installer of Pi Scan.
For DSLR or mirrorless cameras also run `sudo apt install -y gphoto2`.

The last line of the installer asks for a restart:

    sudo reboot

### 5. Check

After the restart Pi Scan opens by itself and fills the screen. Connect both
cameras, switch them on, and insert the scan disk. The screen should show the
serial numbers of the two cameras and the number of the next page. The key Esc
closes Pi Scan; the desktop menu starts it again with Graphics > Pi Scan.

If a camera is missing, close Pi Scan and ask `chdkptp` itself, in a terminal or
in an SSH session:

    chdkptp -r -elist

It should print two lines, each with a different serial number behind `s=`.

## Settings of the scanner

The file `/etc/default/pi-scan` holds the settings. Pi Scan reads them at each
start, and a new installation keeps them.

| Setting | Meaning |
| --- | --- |
| `PI_SCAN_INPUT` | `mouse` for a mouse or trackball on any HDMI screen, `touch` for a touchscreen |
| `PI_SCAN_DISPLAY` | `x11` works on the X11 and on the Wayland desktop of Raspberry Pi OS; `deploy/README.md` describes `wayland` and `auto` |
| `PI_SCAN_WHITE_BALANCE` | White balance of the CHDK cameras: `auto`, also without this line, gives natural colours under most lamps but can differ a little between pages; `daylight`, `tungsten` and `fluorescent` are fixed. Pi Scan 1.5 always used tungsten, which turns white paper blue under most LED lamps |
| `PI_SCAN_CAMERA_ERRORS` | `show` puts the error text of `chdkptp` or `gphoto2` on the screen when a camera fails, `hide` leaves it out; the log on the scan disk always has it. Without this line Pi Scan shows it |
| `PI_SCAN_PEDAL` | `off` if no pedal or switch is connected to GPIO21; `on` uses it, also without this line |

Pi Scan 1.5 made the first choice by shipping two disk images, and the two
remain alternatives rather than a combination. For a touchscreen:

    sudo sed -i 's/^PI_SCAN_INPUT=.*/PI_SCAN_INPUT=touch/' /etc/default/pi-scan

The gestures of two fingers need `PI_SCAN_INPUT=touch`, and an account in the group
`input`. The first account of Raspberry Pi OS is in it; for another account, here
`scanner`, run `sudo usermod -a -G input scanner` and restart.

Other choices are options of the program, such as `--minimum-free-mib`;
`/opt/pi-scan/venv/bin/pi-scan-ui --help` lists them. Add one to the
line `Exec` of `~/.local/share/applications/pi-scan.desktop`, behind `--hardware`
and before the quotation mark. A new installation writes that file again.

A foot pedal that presents itself as a keyboard needs no installation. A switch
between GPIO21 and ground needs one more Python package:

    sudo apt install -y swig liblgpio-dev &&
    /opt/pi-scan/venv/bin/pip install lgpio

Without that package Pi Scan can show the warning `Foot pedal unavailable`. It
then works normally apart from the pedal, and `PI_SCAN_PEDAL=off` removes the
warning.

## Installing on another Linux computer

The installer is written for a comparable computer as well, provided that its
desktop starts the entries in `~/.config/autostart`. It has been tried on
Raspberry Pi OS only. It expects:

- Python 3.13 with `venv` support. Earlier versions are refused.
- `chdkptp`. CHDK support is mandatory, because many supported Canon cameras
  depend on it.
- `udisks2`, providing `udisksctl`, and `lsblk` from util-linux 2.37 or later.
- The system libraries Kivy needs for its SDL2 window.
- The groups `gpio` and `plugdev`. Create a missing one, for example with
  `sudo groupadd --system gpio`.
- `gphoto2` and `libgphoto2` only if you use DSLR or mirrorless cameras. That
  backend is optional, and it is consulted only when no CHDK camera answers.

Then, as the account that uses the desktop:

    tar -xzf pi_scan-2.3.12.tar.gz
    cd pi_scan-2.3.12
    sudo sh deploy/install.sh

## What the installer does

Its optional argument is the account the scanner runs as. Omitted, it uses the
account that invoked `sudo`, which is the one you want. Raspberry Pi OS has
created no default `pi` account since April 2022, so pass the name explicitly
when you install from a root shell, where `sudo` sets nothing to inherit. The
account must be the one that uses the desktop, and it may not be `root`.

The installer refuses to continue unless `python3.13`, `chdkptp`, `lsblk` and
`udisksctl` are all present and the named account exists. It then creates the
`pi-scan` system group, adds the account to `pi-scan`, `gpio` and `plugdev`,
builds a virtual environment at `/opt/pi-scan/venv` that belongs to the account,
installs the application with its `ui` and `hardware` extras, and writes these
files:

| Path | Purpose |
| --- | --- |
| `/etc/default/pi-scan` | the settings of the scanner |
| `/etc/udev/rules.d/99-pi-scan.rules` | camera access for the `pi-scan` group |
| `~/.local/share/applications/pi-scan.desktop` | Pi Scan in the menu of the desktop |
| `~/.config/autostart/pi-scan.desktop` | the start of Pi Scan at login, a link to the menu entry |

Remove the link in `~/.config/autostart` if Pi Scan should start from the menu
only.

## Installing for development or the simulator

    python -m pip install -e ".[dev,ui]"

That gives you the test suite, the linters, and both console commands. The
simulator needs no hardware:

    pi-scan-sim --output simulated-scans --pairs 2 --dng
    pi-scan-ui --output simulated-scans

Omit the `ui` extra if you only want `pi-scan-sim`; `pi-scan-ui` then reports
that Kivy is not installed rather than failing obscurely.

## Verifying an installation

Both console commands accept `--version` without starting Kivy or touching
hardware, which makes them a safe first check:

    /opt/pi-scan/venv/bin/pi-scan-sim --version
    /opt/pi-scan/venv/bin/pi-scan-ui --version

A simulator capture proves the imaging path end to end without a camera:

    /opt/pi-scan/venv/bin/pi-scan-sim --output /tmp/pi-scan-check --pairs 1 --dng

Pages `0000` and `0001` should each have a non-empty JPEG and DNG.

On the scanner itself, the first real run should reach the preparation screen
with both cameras named, and `debug/error.log` on the scan disk should show the
same events in readable form.

## Updating an installed scanner

Copy the new source distribution to the scanner, close Pi Scan, and run the
installer again:

    tar -xzf pi_scan-NEW.tar.gz
    cd pi_scan-NEW
    sudo sh deploy/install.sh

The settings are kept. Then start Pi Scan from the menu, or restart the scanner.

Pi Scan also accepts an update carried on the scan disk, as 1.5 did. Name the
file `pi-scan-update-<major>.<minor>.archive` and put exactly one wheel inside
it at the top level. The wheel must be this project and must carry the version
the file name advertises, or it is refused. An update whose version is not newer
than the running one is ignored. When a valid update is present it is offered on
the preparation screen, and installing it is always an explicit operator action,
with the button Install update from media or the key 2, because it runs code
that arrived on removable media. Pi Scan then ejects the scan disk and closes;
start it again to run the new version. A file name is not a signature: treat the
scan disk as trusted, or do not use this path.

## Uninstalling

Close Pi Scan, then run as the account that uses the desktop:

    rm -f ~/.config/autostart/pi-scan.desktop \
        ~/.local/share/applications/pi-scan.desktop
    rm -rf ~/.local/state/pi-scan
    sudo rm -f /etc/default/pi-scan /etc/udev/rules.d/99-pi-scan.rules
    sudo rm -rf /opt/pi-scan
    sudo udevadm control --reload-rules

The `pi-scan` group and the account's membership of `gpio` and `plugdev` are
left alone, since other software may rely on them. Remove them with `groupdel
pi-scan` and `gpasswd -d` if nothing else needs them. Nothing on the scan disk
is touched.

## When something goes wrong

**`python3.13 is required`, or the same for `chdkptp`, `lsblk` or `udisksctl`.**
The installer found a missing command. Install it and run the installer again;
it is safe to repeat.

**`unknown appliance user` or `invalid appliance user name`.** The argument to
`install.sh` must be an existing account whose name contains only letters,
digits, dot, hyphen and underscore. Omit the argument to install for the account
that invoked `sudo`.

**`the appliance must not run as root`.** Pi Scan runs unprivileged in the
desktop session. Name the account that uses the desktop instead.

**Pi Scan does not open after the restart.** Start it from a terminal on the
desktop, where its messages are shown:

    gio launch ~/.local/share/applications/pi-scan.desktop

A wrong value in `/etc/default/pi-scan` is named there. Kivy, the library that
draws the window, keeps a log of each start in `~/.kivy/logs`; the newest file
is the last start.

**Pi Scan runs, but ejecting the scan disk is refused.** Start it from the menu
or let the desktop start it. The system lets a program of the desktop session
eject a disk, but not a program that was started in an SSH session.

**`Insert one removable storage device`, or `Remove extra storage devices`.** Pi
Scan requires exactly one removable USB volume. A volume mounted at a system
path is never eligible, so the boot medium cannot be selected. Use
`--storage-timeout SECONDS` to make startup waiting finite instead of endless.

**`expected exactly two cameras, found N`.** Both cameras must be connected,
powered on, and out of any date and time prompt. If a camera shows that prompt,
unplug its USB cable, set the clock on the camera, and plug it back in. Then
press 1 or select Try again.

**`chdkptp` reports that a camera cannot be opened.** A program of the desktop
may hold the camera. Stop the photograph import of the desktop, then disconnect
and reconnect the cameras:

    systemctl --user mask --now gvfs-gphoto2-volume-monitor.service \
        gvfs-mtp-volume-monitor.service

**`reports no serial number`.** Configuration is keyed by camera serial, as in
1.5, so a camera that does not report one is refused rather than filed under an
identifier that would change with the USB socket.

**`insufficient storage`.** Free space fell below the reserve checked before
every capture. Change it with `--minimum-free-mib N`; the default is 256.

**`Kivy is not installed; install Pi Scan with the 'ui' extra`.** Reinstall with
`pip install ".[ui]"`, or use `pi-scan-sim`, which does not need it.

**One touch counts twice, or a touch does nothing.** Set `PI_SCAN_INPUT` to
`touch` in `/etc/default/pi-scan` and start Pi Scan again.
