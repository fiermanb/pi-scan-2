# Python 3.13 rewrite release checklist

## Automated software gates

Run from the repository root in a Python 3.13 development environment:

```text
ruff format --check src tests
ruff check src tests
pyright
python -W error -m pytest --cov=pi_scan --cov-report=term-missing -q
python -m compileall -q src/pi_scan tests
python -m pip check
python -m build
sh -n deploy/install.sh
```

The core coverage floor is 90%. The dynamic Kivy shell and the two-line module launcher are
excluded; their import and CLI boundaries remain covered by tests.
Git attributes pin Python, CI, shell, desktop, udev, environment, and documentation files to
LF line endings so Linux deployment files remain executable after Windows development.

## Artifact checks

- Confirm the wheel and source archive both report the intended version.
- Install both the wheel and source distribution in a clean Python 3.13 environment.
- Run `pi-scan-sim --version` and `pi-scan-ui --version` from each installed artifact.
- Run one JPEG+DNG simulator capture from each installed artifact.
- Confirm pages `0000` and `0001` each have a non-empty JPEG and DNG in both outputs.
- Confirm the source archive contains `deploy/install.sh`, `deploy/pi-scan.desktop`,
  `MIGRATION.md`, and `CHANGELOG.md`.
- Confirm legacy top-level Python 2 modules are absent from the wheel.
- Confirm the installer checks for Python 3.13, mandatory `chdkptp`, `lsblk`, and `udisksctl`.

## Release decisions

- Release version selected: `2.4.1`.
- Keep CHDK support mandatory in hardware mode.
- Review `MIGRATION.md`, `CHANGELOG.md`, and the physical-hardware limitation text.
- Review the complete Git diff before staging.
- Commit the rewrite, push the selected fork/branch, and tag only after version approval.

## Deferred hardware qualification

A complete book has been scanned on a Raspberry Pi 5 with a touchscreen and two Canon IXUS 160
cameras with CHDK. Qualification of GPIO, gPhoto2, other cameras and other Raspberry Pi models is
intentionally deferred. This is a documented release limitation, not a passed gate. Keep the
legacy appliance available for such scanners until qualification is performed on the intended
hardware.

The steps of `INSTALL.md`, the start from the desktop, UDisks authorization, scanning,
ejection, and an update from the scan disk were run on Raspberry Pi OS in an emulated
Raspberry Pi with simulated cameras, under Wayland (`labwc`) and under X11. That does not
qualify a physical board. Models other than the Raspberry Pi 5 must not be
described as supported until they have been run on hardware.

Also run there were a scan disk that is pulled out, one that is exchanged for a copy, and a
power failure directly after a reported page pair. The order of the writes was checked with a
copy of the disk after every write step, on FAT, exFAT and ext4. An emulated disk has no
internal cache, so repeat on the hardware:

- Pull the scan disk out directly after `Ready for the next photograph`, for a new pair and for a rescan.
  The reported pages must open on a computer.
- Exchange the scan disk for a copy during a book. The copy must stay unchanged.
- Select Switch left and right, restart, and begin with an empty scan disk and with one that has
  the old sides. The pages must be upright and on the right sides both times.
- Select Done and then New book without taking the disk out. A new folder must begin with page 0.
  Select Done, take the disk out, and check on a computer that it reports no errors.
- Select Done and then Continue last book. The page numbers must go on in the same folder.
- Close Pi Scan during a book and start it again. The same book must go on.
- Open a stored pair on a computer. Both pages must be upright, also in the folder view.
- Leave the cameras idle for a quarter of an hour after a book, then scan the next one with Keep
  focus. Its pages must be as sharp as those of the first book.
- Leave the cameras on for more than an hour after Prepare, then select Focus cameras. The lenses
  must go in and out, and the pages of both cameras must be sharp.
- Capture ten pairs and turn the pages each time as soon as the strip at the top is green. No
  page may be blurred by movement.
- Change the zoom of one camera for a next book. Its test photograph must be sharp, and Keep
  focus must not be offered.
- Switch one camera off before Prepare. A test photograph and Prepare must then show
  `camera not found` without leaving the screen. Switch it on again: both must work, with the
  chosen zoom.
- Switch one camera off during a book and capture. Switch it on again, save the CHDK debug logs
  and select Recover. The next pages must follow the last ones, with the same sides, zoom and
  sharpness.
