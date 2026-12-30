# Preparing the cameras

Do this for both cameras before installing Pi Scan.

| Camera | Follow |
| --- | --- |
| Canon PowerShot A2500, PowerShot ELPH 160 / IXUS 160 | A, then C |
| Another Canon compact camera that CHDK supports | B, then C |
| Nikon 1 J5, or another DSLR or mirrorless camera | D |

Cards and cameras that already work with Pi Scan 1.5 can stay as they are.

CHDK is used at your own risk. For the ELPH 160 / IXUS 160, CHDK reports a few
cameras that failed permanently; the cause is not known for certain.

## A. Write a ready-made card

You need one SD card of 4 GB or more for each camera. Everything on it is
erased.

1. Download the image for your camera:
   - [A2500](http://tenrec.builders/pi-scan/latest/pi-scan-camera-a2500-latest.zip)
   - [ELPH 160 / IXUS 160](http://tenrec.builders/pi-scan/latest/pi-scan-camera-elph160-latest.zip)
2. Unlock the SD card: slide the switch towards the contacts.
3. Write the image with Raspberry Pi Imager (**Use custom**) or another imaging
   program. Do not copy the file to the card.
4. Go on with C.

## B. Make a card with CHDK

These steps are for cameras released in 2011 or later. For older ones, see
[Prepare your SD card](https://chdk.fandom.com/wiki/Prepare_your_SD_card) in the
CHDK wiki.

You need one SD card of 4 to 32 GB for each camera. Everything on it is erased.

1. Unlock the SD card, format it in the camera, and take one photograph.
2. Open <https://build.chdk.photos/>, choose the release branch, and select that
   photograph under **Find Build by Image**. This finds the build for the
   firmware version of the camera. Check each camera: two of the same model can
   have different versions.
3. Download the **Complete build** and unzip it to the top level of the card.
   `DISKBOOT.BIN` and `PS.FI2` must not be inside a folder.
4. Put the card, still unlocked, in the camera. Switch the camera on with the
   Play button.
5. Choose **Firm Update...** in the Canon menu and confirm. This starts CHDK; it
   does not change the firmware.
6. Open the CHDK menu: press the ALT button of your model, named in
   `camnotes.txt` of the build, and then Menu.
7. Choose **Miscellaneous stuff > SD Card > Make Card Bootable**.
8. Switch the camera off and go on with C.

## C. Lock the card and check

1. Lock the SD card: slide the switch away from the contacts. The camera starts
   CHDK only from a locked card.
2. Put the card in the camera and charge the battery.
3. Switch the camera on, without a USB cable. The CHDK logo appears briefly.
4. Set the date and time if the camera asks for them.
5. Switch the camera off and on again. The logo must appear, and no question.

No logo: check the lock, then prepare the card again.

Pi Scan sets the zoom, focus, exposure, flash and image quality itself.

## D. DSLR and mirrorless cameras

These cameras need no CHDK. The model must be in the
[list of gPhoto2](http://www.gphoto.org/proj/libgphoto2/support.php) with support
for image capture. Pi Scan only releases the shutter; set everything else on the
camera.

Settings for the Nikon 1 J5:

| Setting | Value |
| --- | --- |
| Mode | M |
| Shutter speed, aperture, ISO | 1/15 s, f/5.6, 100 |
| White balance | Incandescent, or measured with a gray card |
| Image quality and size | JPEG fine, or NEF + JPEG fine; L |
| Auto distortion control | On |
| Focus mode, AF area | AF-A, Auto-area |
| Zoom | All four edges of the platen just visible |

The J5 loses its zoom when it is switched off. Set it again each time.

On other models, choose comparable settings. JPEG must always be on.

## Next

Install Pi Scan with [INSTALL.md](INSTALL.md). Its step 5 checks the connection
with both cameras.
