# Changelog

## 2.4.1

- The documents state that a complete book has been scanned on a Raspberry Pi 5.

## 2.4.0

- Every book gets its own folder on the scan disk, named `book_<date>_<number>`, for example
  `book_2026-12-31_01`. The pages in it count from `0000`. Existing `images` folders are left as
  they are.
- Done ends a book. A book that was interrupted before that, by a failure or a restart, goes on
  in its own folder.
- The screen after Done has the buttons New book and Continue last book.
- The screen shows the folder of the book with the numbers of its next pages.

## 2.3.13

- After a pair has been stored, the scanning screen shows `Ready for the next photograph` until
  the next capture. While the pair is being stored it shows `Turn the pages - storing the
  photographs`.

## 2.3.12

- A pair is stored faster. The photographs are received and turned in a temporary folder on the
  scanner, and written to the scan disk once instead of twice.

## 2.3.11

- Removed the button Restart cameras. A camera can stay off after a restart, and then has to be
  switched on by hand.
- Pi Scan no longer warns that `gphoto2` is missing when it is not installed. It is only needed
  for cameras without CHDK.

## 2.3.10

- Added the button Restart cameras, also key `2`, to both focus screens. The CHDK cameras restart
  by themselves and are prepared again, after which they have to be focused. When a camera does
  not come back, the screen with the camera settings names it, and Prepare looks for it again.

## 2.3.9

- The strip at the top of the scanning screen is red with `Wait` from the moment of the capture,
  and green with `Turn the pages` as soon as both cameras have finished their exposures. The
  photographs are stored while the pages are being turned.

## 2.3.8

- Before it focuses, each camera retracts its lens and extends it again. The lens of a camera
  that has been on for a long time can have shifted: the camera then reports that it has focused,
  while the pages are blurred, and focusing again does not help. Focusing takes about 8 seconds
  longer. Keep focus does not move the lens.

## 2.3.7

- The pages are stored upright. Pi Scan turns the JPEG files themselves, without decoding and
  saving them again, so nothing of the photograph is lost. The camera data stay in the file; the
  small pictures that cameras add for their own screen are left out. This needs the package
  `libturbojpeg0`. RAW files are not turned, and
  a JPEG that cannot be turned without loss only receives the EXIF mark to show it upright.
- The pictures for the screen are kept on the scanner until Pi Scan closes. The folder
  `images/.pi-scan-previews` that earlier versions left on a scan disk is removed at the start.

## 2.3.6

- The scan disk stays available after Done and after closing Pi Scan, so that the next book can
  go on the same disk without taking it out. It can still be removed safely at that moment. As in
  1.5, Pi Scan unmounts the disk and no longer switches off its power.

## 2.3.5

- The screens say pages instead of text pages.
- Shortened the text on the screen after a camera failure.

## 2.3.4

- Shortened the text on both focus screens to what has to be done first.

## 2.3.3

- The scanner remembers the sides of its two cameras, by their serial numbers. They hold after a
  restart and for every scan disk, and go before the sides in the `pi-scan.conf` of the disk.
- Renamed the button Swap cameras to Switch left and right.

## 2.3.2

- Renamed the button Focus and lock to Focus cameras. The text above it tells that the cameras
  focus by themselves and keep that focus.

## 2.3.1

- Gave the enlarged pages every size between the whole page and twice the original pixels. In
  2.3.0 there was one size only.
- Restored the buttons `+`, `-` and `0` beside the pages. `+` and `-` go on while they are held.
- Loaded each photograph once instead of cutting a window for every movement. The other buttons
  are no longer disabled meanwhile, and the logs have no line for each movement.

## 2.3.0

- Restored the touch controls of the pictures, for test shots and for captured pages: spread two
  fingers to enlarge, drag with one finger, pinch to see the whole page. Both pages move
  together, as in 1.5.
- Added the double tap, or double click, which enlarges a spot or goes back to the whole page.
- Made an enlarged page follow a finger or a key at once, and kept it inside its own place.

## 2.2.0

- Changed the white balance of CHDK cameras from tungsten to automatic, so that white paper is
  not blue under a lamp of another colour. The setting `PI_SCAN_WHITE_BALANCE` chooses `auto`,
  `daylight`, `tungsten` or `fluorescent`.
- Added a warning that names the camera when it found nothing to focus on, also after Recover.
  The operator can focus again or go on with the lens as it stands.

## 2.1.1

- Locked the focus of a CHDK camera only after the camera has finished focusing. A lock after
  a fixed half second, as in 1.5, can come too early, and the camera then focuses again for
  later pages. A camera that does not finish within five seconds is reported.

## 2.1.0

### Cameras

- Passed Lua commands to `chdkptp` in the form it accepts. 2.0.0 found CHDK cameras but could
  not prepare them.
- Added the error text of `chdkptp` and `gphoto2` to the logs and, unless
  `PI_SCAN_CAMERA_ERRORS=hide` is set, to the screen.
- Told harmless `chdkptp` messages apart from camera entries, so they no longer end the search
  for the cameras.
- Restored the search for a camera that was switched off or disconnected. Before scanning, test
  shots, Prepare and Turn off cameras find it. During a book Recover finds it, prepares and
  focuses both cameras, and goes on at the same page. Its ROM log can be saved before that.
- Added `CAMERAS.md`, the preparation of the cameras before the installation.

### Screens and controls

- Restored large previews on the scanning screen and large test shots on the preparation
  screen, with the buttons in rows below them. The test shots change sides with their cameras
  and can be enlarged to their original pixels.
- Restored a button and a key for each direction of zoom and shutter speed, and the key that
  takes a test shot with both cameras at once.
- Restored the return to a first screen after a finished book, which begins the next book,
  turns off the cameras or closes the program.
- Restored the setup of the cameras for the next book. Sides, zoom, shutter speed and focus stay
  as they are until the operator changes them or focuses again, and the settings are saved on
  the disk of each book.
- Kept both previews in their places when they are touched, and showed each new test shot,
  rescan and enlarged window instead of the picture before it.
- Counted each touch once under a desktop. Accepted the numeric keypad, Enter and Tab as Kivy
  delivers them on a Raspberry Pi, and made a key that is held down act once.
- Added the setting `PI_SCAN_PEDAL`; `off` starts without the GPIO21 pedal and its warning.

### Failures and the scan disk

- Completed pages, settings and CHDK logs on the disk under their final names before
  reporting them. A FAT disk otherwise lists a renamed file as empty until the system writes
  its directory entry, up to half a minute later.
- Recognized the scan disk of a session by a file that no other disk has. Nothing is written to
  another disk, which is used after a new start with its own page numbers and settings. A disk
  that is put back continues the session.
- Checked the next two page numbers before every capture, and continued after the last page when
  one of them is in use.
- Led every failure of a capture to the recovery controls, including a disk that refuses the
  files, and named the reason on the screen.
- Named the reason of a failed ejection on the screen, and showed until the ejection is complete
  that the disk must not be removed.
- Made a failed start repeatable from the screen, after the disk or the cameras were corrected,
  and reported a swap of the cameras that could not be saved.

### Installation

- Started the appliance from the desktop session of the scanner account, at login and from the
  menu, because UDisks lets only that session eject the scan disk without a password. It runs
  on the X11 and on the Wayland desktop of Raspberry Pi OS. A repeated installation keeps the
  settings of the scanner and removes the service of 2.0.0.
- Closed the program after an installed update; the next start runs the new version.
- Physical Raspberry Pi and camera qualification is deferred.

## 2.0.0

### Verified against Pi Scan 1.5

A behaviour-level comparison against the 1.5 tree was carried out before release, and the
differences it found were resolved in favour of the original appliance:

- Restored the per-screen numeric keypad map, so a keypad-only console remains operable. As
  in 1.5, no digit captures a page.
- Restored full-resolution focus checking. Zooming past 1:1 now shows an unscaled window cut
  from the captured page instead of magnifying the fitted preview.
- Restricted removable-storage selection to the USB bus as 1.5 did, and excluded volumes
  mounted at system paths, so the appliance can never select or power off its own disk.
- Corrected the CHDK speed argument: the market ISO is converted to APEX96 and passed as
  `svm`, matching `util.iso_to_sv96` as used by 1.5.
- Keyed camera configuration by serial number alone, refusing cameras that report none
  rather than using a port-derived identifier that moves between USB sockets.
- Restored 1.5's zoom-step rounding, which differs from Python 3's on exact halves.
- Restored the audible failure tone on both cameras, the camera power-off control, the
  `debug/error.log` diagnostic file, forced ejection after a 60-second grace period, and
  updates carried on the scan media.
- Restored 1.5's discovery order, where gPhoto2 is consulted only if no CHDK camera answers,
  so a session cannot mix the two backends.

### The rewrite

- Replaced the legacy working tree with the standalone Python 3.13 `pi_scan` package while
  retaining the original repository history.
- Added mandatory CHDK discovery, configuration, capture, DNG, test-shot, and ROM-log support.
- Added optional gPhoto2 discovery and JPEG/RAW capture support, used only when no CHDK
  camera answers.
- Added transactional paired capture, durable rescan rollback, restart-safe numbering, and
  removable-media capacity and lifecycle management.
- Hardened capture publication to reject symbolic links, unsupported formats, and RAW-only
  camera results before files are committed or page numbering advances.
- Made restart numbering count only supported regular capture files, ignoring numeric-looking
  directories and symbolic links.
- Hardened removable-media startup with finite deadlines, one absolute mount-point requirement,
  durable write probing, managed-path symlink/type rejection, and safe ejection after validation
  failures.
- Added strict duplicate-device and stable-identity handling, finite camera command deadlines,
  typed process-launch failures, and primary-error preservation during CHDK diagnostic cleanup.
- Added simulator and Kivy appliance modes, GPIO21 pedal support, structured diagnostics,
  persistent hardware warnings, and recovery controls.
- Added Raspberry Pi deployment templates and Python 3.13 CI covering Ruff, strict Pyright,
  pytest, byte-compilation, installer syntax, standard artifact construction, and an
  installed wheel and source-distribution simulator smoke test.
- Included appliance deployment templates in the source distribution.
- Enforced a 90% coverage floor for the framework-neutral rewrite core.
- Promoted Python warnings and Ruff security rules to enforced CI failures.
- Added a reproducible release checklist with deferred hardware qualification clearly marked.
- Pinned source and Linux deployment files to LF line endings across platforms.
- Added hardware-free `--version` reporting to both packaged console commands.
- Rejected duplicate legacy JSON keys and cleared stale camera-side roles when persisting a new
  pair without discarding disconnected-camera zoom or shutter settings.
- Added installer preflight checks for Python 3.13, mandatory `chdkptp`, `lsblk`, and
  `udisksctl`, validated the interpolated appliance username, and removed assumptions about
  same-named user groups in the systemd unit.
- Made hardware Finish include safe ejection before reporting success, leaving the workflow
  retryable when unmount or power-off fails.
- Rejected unknown gPhoto2 auto-detection output instead of silently treating unparsed cameras
  as absent.
- Physical Raspberry Pi and camera qualification is deferred.
