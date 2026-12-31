# Migrating from Pi Scan 1.5

This repository is the standalone Python 3.13 successor to the legacy Python 2 appliance.
Its Git history retains the legacy implementation, while the current tree contains only the
Python 3.13 product. Deployment uses `/opt/pi-scan` and does not overwrite an existing legacy
appliance checkout.

## Compatible data

- Existing `pi-scan.conf` camera positions, CHDK zoom values, and shutter values are loaded
  directly, provided the camera's serial number is unchanged. Configuration is keyed by
  serial exactly as in 1.5, and a camera that reports no serial is refused rather than
  filed under a port-derived key that would move with the USB socket.
- Existing numeric JPEG and supported RAW regular files reserve their page numbers. Numeric
  directories and symbolic links are ignored. A new session continues at the next even page.
- New captures retain four-digit page padding and use lowercase extensions. `.jpeg` is
  canonicalized to `.jpg`.

## Runtime differences

- CHDK support is mandatory and is always discovered in hardware mode.
- gPhoto2 is consulted only when no CHDK camera answers, as in 1.5, and may be disabled
  entirely with `--no-gphoto`. A session never mixes the two backends.
- Hardware mode requires exactly one removable filesystem on the USB bus with one absolute
  mount point. Volumes mounted at system paths are never eligible.
  Captures are stored under its `images` directory; configuration and diagnostics remain on
  that removable volume.
- Each camera must return a JPEG for the scanner preview; supported RAW files remain optional
  sidecars. Invalid, unsupported, symlinked, or RAW-only results are rejected before commit.
- Managed `images`, `debug`, preview, configuration, and event-log paths on removable media may
  not be symbolic links and must have the expected directory or regular-file type.
- Pages, settings and CHDK logs are completely on the disk before the screen reports them. 1.5
  left the writing to the operating system, which can take half a minute.
- Before every step Pi Scan checks that the scan disk is the one it began with, by the number in
  `debug/session.txt`, and writes nothing to another one. 1.5 had no such check.
- As in 1.5, the next book starts with the sides, zoom, shutter speed and focus of the last one,
  and the zoom and shutter speed in the `pi-scan.conf` of its disk go before them. The sides are
  kept on the scanner as well, and those go before the disk; 1.5 kept them on the disk only. The
  button Keep focus does what Next did
  on the focus screen of 1.5. It is offered only while both cameras are still locked at the zoom
  in use.
- The pages are stored upright, without loss of quality. A photograph whose size is not a whole
  number of JPEG blocks only receives the mark (EXIF orientation) by which programs turn it. 1.5 turned only the pictures on its
  screen and stored the photographs lying down.
- As in 1.5, two fingers enlarge the pages, one finger moves them, and the buttons `+`, `-` and
  `0` stand beside them. The double tap is new, and so are the bounds: a page is not made
  smaller than its place, nor larger than twice its original pixels, nor moved out of its place.
- Pi Scan tells when a camera found nothing to focus on, and asks whether to focus again or to
  go on. 1.5 went on without a message.
- The cameras retract and extend their lenses before focusing. 1.5 focused with the lens as it
  stood.
- Restart cameras on the focus screens lets both CHDK cameras start again. 1.5 could only turn
  them off.
- The strip at the top of the scanning screen is red until both exposures are over, and then
  green. 1.5 had no such signal.
- The white balance is `auto` unless `PI_SCAN_WHITE_BALANCE` names another. 1.5 always used
  tungsten; `PI_SCAN_WHITE_BALANCE=tungsten` gives the colours of 1.5.
- Another zoom, also one from the next disk, is set when the cameras are prepared, and then they
  have to be focused. 1.5 set it with the next test shot only.
- A test shot leaves a kept focus alone unless the zoom has changed. 1.5 released the lock for
  every test shot of the zoom or the shutter, and still offered Next.
- As in 1.5, a camera that was switched off or disconnected is found again, also for its ROM
  log. Before scanning, the next test shot or Prepare finds it, and the screen stays. During a
  book Recover finds it, prepares and focuses both cameras, and returns to scanning. 1.5 went
  back to its camera screen in both cases, and also took another camera instead of the lost one.
- Saving a new even/odd pair clears roles from disconnected cameras while retaining their zoom
  and shutter settings. Duplicate JSON keys are rejected as ambiguous.
- The GPIO21 active-low pedal is enabled by default. A GPIO failure leaves touch and
  keyboard input operational and produces a visible warning.
- The numeric keypad map is preserved per screen, and no digit captures a page. The section
  Keyboard of `README.md` lists the keys.
- Diagnostics are written twice: `debug/events.jsonl` for machine reading and
  `debug/error.log` in the timestamped line format 1.5 used.
- Zoom steps use 1.5's rounding, so a camera reporting an odd number of zoom steps frames
  identically to the old appliance.
- Ejection is retried for 60 seconds and then forced, as in 1.5.
- `pi-scan-update-<major>.<minor>.archive` on the media is still offered as an update, but it
  must now contain one Pi Scan wheel, whose version must match the one the archive's name
  advertises. The wheel is installed into `/opt/pi-scan/venv` rather than unpacked over a
  source tree.
- Python 3.13 is required. The deployment templates install the application under
  `/opt/pi-scan` without overwriting a legacy source checkout.
- The appliance is a program of an ordinary Raspberry Pi OS desktop, and closing it leads
  back to that desktop. It starts at login and from the menu, and looks for the scan disk at
  once; 1.5 was the only program of its image, and its first screen waited for Begin Scanning.
  Done leads to such a screen, as in 1.5.

## Current qualification boundary

The simulator, adapters, transaction logic, packaging, and deployment templates are covered
by automated tests. Installation and scanning were also run on Raspberry Pi OS in an emulated
Raspberry Pi with simulated cameras, on the Wayland desktop `labwc` that current releases
start and on the X11 desktop.

Physical Raspberry Pi and camera qualification is intentionally deferred, and so are the
Raspberry Pi 5, the GPIO pedal and a real touchscreen. Keep the legacy appliance available
until the rewrite has been validated on the intended scanner hardware.
