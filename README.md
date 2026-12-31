# Pi Scan 2 Overview

Pi Scan is a camera controller for dual-camera book scanners. It locates two cameras, maintains their odd and even page assignments, captures both pages simultaneously, and writes the results to removable storage in reading order. It was originally made for the Archivist book scanner from the DIY Book Scanner community, but nothing in the software requires that particular frame.

Pi Scan 2 is a rewrite of the original appliance. The old program was tied to Python 2 and an aging Raspberry Pi image. This version keeps the scanning workflow and the useful parts of the old configuration format, but runs as an ordinary Python application that can be installed and updated without rebuilding an operating-system image.

Pi Scan is a machine controller rather than a general camera application. It expects exactly two cameras and one removable scan disk, and it assumes the cameras are mounted over the left and right pages of an open book. Within that scope there are correspondingly fewer decisions to make while scanning.

## Requirements

For a working scanner you need:

* A Raspberry Pi or similar Linux computer with a desktop session
* Two supported cameras and their USB cables
* `chdkptp`, which the installer requires whichever cameras are used, and CHDK on each
  Canon compact camera
* A USB stick, USB hard disk, or card reader for the scanned pages
* A screen and at least one input device
* Python with virtual-environment support
* `udisks2` and `lsblk` for finding, mounting, and ejecting the scan disk

Pi Scan 2 requires Python 3.13. The installer looks for `python3.13` specifically, so earlier versions will not install. The package metadata accepts later versions, but they are neither tested nor listed as supported. [INSTALL.md](INSTALL.md) lists the exact software this release needs.

CHDK support is an essential part of the hardware application. Pi Scan always looks for CHDK cameras first. `gphoto2` is only needed for DSLR and mirrorless cameras, and is tried only when no CHDK camera answers. A session does not mix CHDK and gPhoto2 cameras.

## Input Device Options

Avoid a USB hub if at all possible. In the original Pi Scan a substantial share of reported problems turned out to be hub-related, and went away once the devices were connected to the Raspberry Pi directly.

### Touch Screen or Mouse

The graphical interface can be operated by touch or with a mouse. As in Pi Scan 1.5, the two are alternatives chosen once for the console rather than at runtime: a mouse and any HDMI screen, or a touchscreen such as the official one of Raspberry Pi. Set `PI_SCAN_INPUT` in `/etc/default/pi-scan` to `mouse` or `touch`, or pass `--input` when running the command directly. The choice applies from the next start of Pi Scan.

### Keyboard

A complete book can be scanned from a keyboard alone. Enter performs the main action shown on the current screen. Tab switches the left and right cameras until the scanning screen appears. Esc closes Pi Scan and ejects the scan disk.

On the screen with the camera settings, these keys choose the previous and the next value:

* `U` and `I` for the zoom of the even camera, `O` and `P` for that of the odd camera
* `H` and `J` for the shutter speed of the even camera, `K` and `L` for that of the odd camera

Use `+`, `-`, and `0`, or the buttons of the same names beside the pages, to enlarge, reduce, and reset the pictures on the screen: the test photographs, or the previews of the last pair. While they are enlarged, pan them with the arrow keys, WASD, or `2`, `4`, `6`, and `8`.

On a touchscreen, spread or pinch two fingers to give the pages any size, up to twice that of the original pixels, and drag them with one finger. A double tap shows the original pixels at that spot, and a second one the whole page. With a mouse, double-click and drag. Both pages always move together.

During scanning, Space, B, or C captures a page pair. R rescans the previous pair. X starts recovery after a camera failure. A key that is held down acts once, unless it enlarges, reduces, or pans the pictures.

The numeric keypad behavior from Pi Scan 1.5 is retained. Its meaning depends on the screen:

* `1` prepares the cameras, focuses them or keeps the focus of the last book, starts recovery, tries a failed start again, or begins with the next book or another disk
* `2` installs an offered update, saves a CHDK log, or turns off the cameras
* `3` takes a test photograph with both cameras, focuses, rescans, or saves a CHDK log
* `5` switches left and right, or finishes the book
* `9` closes Pi Scan after a finished book

No number key captures a page pair, so an accidental keypress cannot consume the next two page numbers.

### USB Foot Pedal

Most inexpensive USB pedals present themselves as keyboards. Configure the pedal to send Space, B, or C and it will trigger a capture while the scanning screen is open.

### Industrial Foot Pedal, Button, or Microswitch

A switch between GPIO21 and ground can be used as a capture pedal. Pi Scan configures that pin as an active-low input. The pedal takes photographs only on the scanning screen. It does nothing while zoom, shutter or focus is being set, and nothing while a capture failure is displayed, so acknowledging that failure cannot consume a page pair.

The application continues to accept touch and keyboard input if GPIO cannot be opened, and shows a warning instead of refusing to start. [INSTALL.md](INSTALL.md) names the package that GPIO needs on a Raspberry Pi.

## Cameras

### CHDK Cameras

CHDK must already be installed on each camera and must boot when the camera is turned on; [CAMERAS.md](CAMERAS.md) gives the steps. Install the complete CHDK build made for the camera's exact Canon firmware version. A build for a model with a similar name, or even for a different firmware revision of the same model, is not a substitute.

Pi Scan communicates with CHDK through the `chdkptp` command-line client. Each camera must:

* appear in `chdkptp -r -elist` with a stable serial number
* support remote Lua commands
* report its optical zoom steps
* support autofocus locking
* return a JPEG through CHDK remote capture

Configuration is stored by serial number, not by USB socket. This lets the cameras be unplugged without losing their odd/even assignment. A camera reporting `s=nil` is refused because a bus address would change whenever it was reconnected.

CHDK supports many Canon cameras, but not every CHDK port necessarily provides every operation Pi Scan needs. Before relying on a new camera model, test the commands above with both cameras connected and make several complete page captures. A CHDK splash screen proves that CHDK booted; it does not by itself prove remote-capture compatibility.

### DSLR and Mirrorless Cameras

When no CHDK camera is found, Pi Scan can use two cameras reported by `gphoto2`. Focus, optical zoom, and most camera setup remain under the control of the camera itself. Set both cameras up before starting and remember that some settings, particularly zoom and manual focus, may be lost when a camera is powered off.

The gPhoto2 backend is optional; install it only when it is needed. Use `--no-gphoto` when diagnosing a CHDK scanner, so that an unrelated PTP entry cannot obscure the fault being investigated.

## Installation

Pi Scan 2 is distributed as a Python package rather than a complete Raspberry Pi disk image. This is less convenient than writing a single image, but the scanner is no longer fixed to the operating system that was current when the image was built.

The complete installation, from an empty SD card to a running scanner, is described in [INSTALL.md](INSTALL.md). It ends with the installer, run from an unpacked source release or Git checkout:

```sh
sudo sh deploy/install.sh
```

The installer creates an isolated environment under `/opt/pi-scan`, puts Pi Scan in the menu and in the login programs of the desktop, adds USB-camera access rules, and gives the scanner account access to the cameras and GPIO. It refuses to install Pi Scan for root.

Pi Scan runs in the desktop session of the scanner account, on the Wayland desktop that Raspberry Pi OS starts as well as on its X11 desktop. [deploy/README.md](deploy/README.md) explains why it is not a system service, and what the display and input settings do.

For development, or to try the interface without cameras:

```sh
python -m pip install -e ".[dev,ui]"
pi-scan-sim --output simulated-scans --pairs 2 --dng
pi-scan-ui --output simulated-scans
```

The simulator creates ordinary page files and exercises the same session and publication logic used by the hardware application. It does not demonstrate that USB, GPIO, Kivy, or UDisks work on a particular Raspberry Pi.

## Preparing the Cameras and Scan Disk

Lock each CHDK camera's SD card if that is how its boot method starts CHDK. Turn the cameras on and wait for the CHDK splash screen. If a camera asks for the date or time, disconnect USB, answer the question on the camera, and reconnect it afterwards.

Confirm both cameras before starting:

```sh
chdkptp -r -elist
```

There should be two entries, each with a different non-`nil` serial number.

Put the scan disk in its reader before beginning. Pi Scan accepts exactly one removable USB filesystem and will not select the boot disk or a volume mounted at a system location. It creates these items on the scan disk:

* `book_<date>_<number>/` for each book, for example `book_2026-12-31_01/`, with numbered JPEG and optional RAW files
* `pi-scan.conf` for camera sides, zoom, and shutter choices
* `debug/error.log` for a readable error history
* `debug/events.jsonl` for detailed machine-readable events
* `debug/book.txt`, which names the last book and tells whether it is finished
* `debug/session.txt`, by which Pi Scan recognizes the disk that it began with

Every book has its own folder, in which the pages count from `0000`. The number in its name counts the books of that day, and the folder appears when the first pages are stored. A book ends with Done. If Pi Scan stops before that, the next start goes on in the same folder after its last page. Folders that are already on the disk are left alone, also the folder `images` of earlier versions.

Before each step Pi Scan checks that the disk it began with is still in its place. It writes nothing to another disk, not even to one with the same name or to a copy. [The Disk Was Pulled Out or Exchanged](#the-disk-was-pulled-out-or-exchanged) describes how to go on.

## Usage

An installed scanner starts Pi Scan by itself when the desktop appears. Start it again from the desktop menu with Graphics > Pi Scan. Do not start it from an SSH session: the system lets only a program of the desktop eject the scan disk.

For a temporary hardware run from a development checkout, use this in a terminal on the desktop:

```sh
python -m pip install -e ".[ui,hardware]"
pi-scan-ui --hardware
```

Pi Scan waits for the scan disk, verifies that it can write to it, and then searches for the cameras. Both cameras must be present before scanning begins. If something is missing, the screen names it; correct it and select Try again, or press Enter or `1`.

### Scanning Steps

1. Insert the scan disk and turn on both cameras. Wait for CHDK to finish booting before connecting them if that is what their boot method requires.
2. Start Pi Scan if it is not open yet. Check that it shows two different cameras, and the folder of the book with the number of its next pages: 0 for a new book, or the number after the last page of a book that was not finished.
3. Assign the cameras to the odd and even pages. Test Even and Test Odd take a test photograph and show it above the buttons of that camera; `3` does so with both cameras at once. If the pages appear upside down and on the wrong side, select Switch left and right before focusing, and the test photographs change sides with them. The scanner remembers the sides by the serial numbers of the cameras, also after a restart and with another scan disk. Select the button again only after the cameras themselves have changed places.
4. Adjust zoom and shutter speed if necessary. Below each page, `<` chooses the previous value and `>` the next one. Take another test photograph to see the result, and enlarge it to judge it by its original pixels. The chosen values are saved when the next test photograph is taken, when a button of the bottom row is used, or when Pi Scan closes. Test photographs do not consume page numbers, so this is the right time to experiment.
5. Put two pages with plenty of printed detail against the platen and focus the cameras. The lenses go in and out once, so that a camera that has been on for a long time also focuses correctly. Pi Scan then autofocuses once and locks the focus, for this book and for the next ones. If a camera finds nothing to focus on, for example because the platen is empty, the screen names it. Place printed pages against the platen and select Focus cameras again. Keep focus goes on with the lens as it stands, which usually gives blurred pages.
6. Take the first pair, then enlarge and pan the previews to inspect focus. An enlarged preview is drawn from the photograph itself, and it stays enlarged for the following pairs until you select `0`.
7. Put the book in position and press the pedal, Space, B, or C. Both cameras capture at once. The strip at the top of the screen is red with `Wait` until both photographs have been taken. When it is green with `Turn the pages`, turn the pages while Pi Scan stores the photographs. If a failure appears after that, turn back to the last pages, because they were not stored. Pi Scan publishes neither page unless both JPEGs are valid. When the screen shows `Ready for the next photograph`, both pages are completely written to the scan disk, and you can take the next pair.
8. Turn the page while the images are being processed. Check the first few pairs carefully and keep checking at intervals, because a camera that has shifted is otherwise not discovered until the book is finished.
9. Use Rescan if the previous pair is blurred, obstructed, or otherwise wrong. The old pair is kept unless its replacement is completely written.
10. Select Done, or press `5`, when the book is finished. Pi Scan writes everything to the scan disk, closes it, and then shows that the disk can be removed. Do not pull the disk out before that message: a pair that is being taken at that moment is lost, and a computer may afterwards ask to check the disk for errors.
11. For the next book leave the scan disk in or insert another one, and select New book, or press Enter or `1`; then continue with step 2. The cameras stay set up, as [The Next Book](#the-next-book) describes. Continue last book, or `3`, goes on with the last book on the inserted disk instead, for example to focus again or to change the shutter speed halfway through a book. The same screen has buttons that turn off the cameras and close Pi Scan.

The colours of CHDK cameras are set by their white balance. `PI_SCAN_WHITE_BALANCE` in `/etc/default/pi-scan` is `auto` unless it is changed: white paper is then white under most lamps, but the colours can differ a little from page to page. `daylight`, `tungsten` and `fluorescent` are fixed and keep all pages equal; use the one with which white paper looks white under your lamp.

Before every capture Pi Scan keeps a free-space reserve of 256 MiB. The hardware command's `--minimum-free-mib` option changes that value when a different reserve is appropriate. `--storage-timeout` makes the wait for a scan disk finite instead of indefinite, and `PI_SCAN_PEDAL=off` in `/etc/default/pi-scan`, or the option `--no-gpio`, disables the GPIO pedal and its warning when no switch is wired.

### The Next Book

The next book starts with the sides, zoom, shutter speed and focus that the cameras had for the last one. If its disk already has a `pi-scan.conf`, the zoom and shutter speed in that file are used instead. The sides are always those that the scanner remembers for these two cameras. Prepare saves the values in use on the disk, so that the book can be continued with them after Pi Scan was closed.

After Prepare the screen offers to keep the focus:

* Keep focus, Enter, or `1` leads straight to the scanning screen.
* Focus cameras, or `3`, focuses again. First put two pages with plenty of printed detail against the platen.

A test photograph shows beforehand whether the pages will be sharp: it is taken with the focus of the last book, as long as the zoom stays the same.

Keep focus is not offered when the zoom of a camera was changed, when a camera was switched off or disconnected, or when Pi Scan was started again. The cameras then have to be focused as for the first book.

### After Capture

Pi Scan controls capture only. The scan disk will contain alternating odd and even JPEG files named `0000.jpg`, `0001.jpg`, and so on. They are upright: Pi Scan turns each photograph without loss of quality before it stores it. RAW files stay as the camera made them. Cropping, deskewing, page cleanup, OCR, and assembly into PDF or another format are separate post-processing jobs. ScanTailor and similar programs can perform much of that work.

## Troubleshooting

Pi Scan records both a readable error history and detailed machine-readable events on the scan disk. Start with `debug/error.log`; use `debug/events.jsonl` when that is not enough. When a camera fails, the log and the screen also give the error text of `chdkptp` or `gphoto2`; `PI_SCAN_CAMERA_ERRORS=hide` in `/etc/default/pi-scan` keeps it off the screen.

### A Camera Is Missing

Close Pi Scan and run `chdkptp -r -elist` as the same account that runs Pi Scan. Check that both cameras are powered on, CHDK has booted, and neither camera is waiting for its date and time to be set. Desktop photo importers can claim a PTP camera before `chdkptp` reaches it; [INSTALL.md](INSTALL.md) shows how to stop them.

If the application says a camera has no serial number, inspect the `s=` field from `chdkptp`. Pi Scan cannot safely remember a camera by a temporary USB bus address.

### A Camera Was Switched Off

Switch the camera on again and wait until CHDK has started. Pi Scan finds it when a step needs it, and it keeps its side, zoom and shutter speed:

* Before scanning, repeat the step that failed: the test photograph or Prepare.
* During a book, select Recover. It focuses both cameras again, because a camera that was off has lost its focus. [Capture Failure](#capture-failure) describes this.

While the camera is not connected or still starting, the screen shows `camera not found` and stays where it is. Repeat the step when the camera is ready. Only the two cameras that were found at the start are accepted: to go on with another camera, close Pi Scan and start it again.

### Capture Failure

If either camera returns an empty or invalid photograph, or does not answer, neither half of the pair is added to the book. The screen then offers two ways to go on:

* Continue, Enter, or `1` returns to the scanning screen and leaves the cameras as they are. Try the pair again.
* Recover, or X, searches for both cameras again, prepares them, and focuses them. Use it after a camera was switched off or disconnected. First switch the camera on, wait until CHDK has started, and put two pages with plenty of printed detail against the platen. The book goes on at the same page, with the same sides, zoom and shutter speed.

When the focusing failed, or when a camera that is connected could not be prepared, only Recover is available, also with Enter or `1`.

Repeated failures usually call for power-cycling the affected camera and checking its USB cable.

CHDK cameras sound their failure tone when possible. The recovery screen can also save the camera ROM log under `debug/` on the scan disk. If the camera stopped by itself, first switch it on again.

### The Scan Disk Is Missing

Only one removable USB filesystem may be attached. Remove spare card readers and USB disks. Pi Scan will not use a volume that contains the running system, even if Linux labels that volume removable.

If mounting is refused, the scanner account does not have the required UDisks authorization. That is the case when Pi Scan was started outside the desktop session, for instance over SSH. Do not solve this by running Pi Scan as root. Follow the UDisks notes in [deploy/README.md](deploy/README.md).

### The Disk Was Pulled Out or Exchanged

Page pairs that the screen has reported stay complete, also when the disk is pulled out or the power fails. A pair that was being taken at that moment is not added to the book.

Without the disk the next step fails with the message that the storage is not inserted. Insert the same disk again, select Continue if the screen shows that button, and repeat the step. The book goes on where it was.

If another disk is in its place, Pi Scan writes nothing to it and shows the message `This is not the storage that Pi Scan began with`. There are two ways to go on:

* To use the other disk, select Begin scanning, or press Enter or `1`. It gets a new book, or goes on with its own unfinished one, and its own settings are used if it has them.
* To go on with the first disk, exchange the two again and then select Begin scanning. The book goes on after its last page.

Either way select Prepare again. The focus can be kept, as for [the next book](#the-next-book). When Pi Scan is closed instead, it does not eject the other disk.

### The Disk Cannot Be Ejected

Pi Scan retries normal ejection for a minute before attempting a forced unmount, since large writes may still be reaching the device. If that also fails, the screen shows `Finish failed` with the reason, and the interface stays open rather than reporting that removal is safe. Close every other program that uses the disk and select Done again.

### No Window Appears

Start Pi Scan from a terminal on the desktop, where it shows its messages:

```sh
gio launch ~/.local/share/applications/pi-scan.desktop
```

A wrong value in `/etc/default/pi-scan` is named there. The newest file in `~/.kivy/logs` is the log of the last start.

### Pi Scan Stops Unexpectedly

Keep the scan disk inserted and copy `debug/error.log` and `debug/events.jsonl` before starting over. Existing published page pairs remain intact. Temporary or recovery files are also retained when deleting them would risk losing the only copy of an image. They are in the folder of the book, in hidden folders named `.pi-scan-capture-...`; after an interrupted rescan the folder `backups` in one of these can hold the old pages. Once the pages of the book are complete, these folders can be deleted.

## Updating

To update a scanner, run the installer of the new release over the old one, as described in [INSTALL.md](INSTALL.md); the settings are kept. Pi Scan can also offer an update wheel placed on the scan disk in a file named `pi-scan-update-<major>.<minor>.archive`. The archive must contain exactly one Pi Scan wheel whose version agrees with the archive name. After the installation Pi Scan ejects the disk and closes; the next start runs the new version.

Installing an update from removable media runs code from that media. Pi Scan therefore never installs it silently. Only accept an update from a source you trust.

## Version Notes

### 2.4.1

* The installation guide states that a complete book has been scanned on a Raspberry Pi 5

### 2.4.0

* Every book gets its own folder, with pages that count from 0
* The last book can be continued after Done

### 2.3.13

* The scanning screen keeps showing when it is ready for the next photograph

### 2.3.12

* Page pairs are stored faster

### 2.3.11

* No warning about `gphoto2` when it is not installed

### 2.3.9

* A red and green signal on the scanning screen shows when the pages can be turned

### 2.3.8

* The cameras retract and extend their lenses before focusing, because the pages could be blurred when a camera had been on for a long time

### 2.3.7

* The pages on the scan disk are upright
* The pictures for the screen are no longer stored on the scan disk

### 2.3.6

* After Done the next book can go on the same scan disk, without taking it out

### 2.3.5

* The screens say pages instead of text pages

### 2.3.4

* Shorter text on the focus screens

### 2.3.3

* The scanner remembers which camera is on which side, for every scan disk and after a restart
* The button Swap cameras is now named Switch left and right

### 2.3.2

* The button Focus and lock is now named Focus cameras, because the cameras do the rest by themselves

### 2.3.1

* Any size between the whole page and twice the original pixels, with the fingers, the keys, or the buttons `+`, `-` and `0` beside the pages

### 2.3.0

* Restored enlarging and moving the pages with the fingers on a touchscreen, and added the double tap

### 2.2.0

* Natural colours: the cameras now use automatic white balance, and a fixed one can be chosen
* A warning when a camera could not focus, with the choice to focus again or go on

### 2.1.1

* Waited until both cameras have finished focusing before the focus is locked

### 2.1.0

* Corrected the commands to CHDK cameras, which 2.0.0 found but could not prepare
* Restored more of the 1.5 workflow: large previews, test photographs, and camera settings and focus that stay for the next book
* Pages complete on the scan disk before they are reported, and nothing written to an exchanged disk
* Start from the desktop, and settings for the pedal and for camera error texts

### 2.0.0

* Rewritten for modern Python while retaining the Pi Scan 1.5 scanning workflow
* Replaced the embedded Python/Lua camera bridge with supervised `chdkptp` commands
* Preserved serial-based camera configuration, zoom and shutter choices, page naming, keypad controls, focus locking, failure tones, ROM logs, and removable-media updates
* Added transactional paired capture and rescan so incomplete page pairs are not published
* Added a simulator, automated tests, structured diagnostics, packaging, and deployment files

For detailed changes from the Python 2 appliance, see [MIGRATION.md](MIGRATION.md) and [CHANGELOG.md](CHANGELOG.md).
