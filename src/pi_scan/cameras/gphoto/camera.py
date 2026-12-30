"""gPhoto2 camera implementation for DSLR and mirrorless cameras."""

from collections.abc import Sequence
from pathlib import Path

from pi_scan.cameras.base import CAPTURE_IMAGE_SUFFIXES, CameraIdentity

from .discovery import GphotoDevice
from .errors import GphotoCaptureError
from .transport import GphotoTransport


class GphotoCamera:
    def __init__(self, device: GphotoDevice, transport: GphotoTransport) -> None:
        self.device = device
        self.transport = transport
        self._focus_confirmed = False

    @property
    def identity(self) -> CameraIdentity:
        return self.device.identity

    @property
    def holds_focus(self) -> bool:
        """Whether the operator has confirmed the focus, which the camera keeps itself."""
        return self._focus_confirmed

    def continue_from(self, earlier: object) -> None:
        if isinstance(earlier, GphotoCamera) and earlier.device == self.device:
            self._focus_confirmed = earlier._focus_confirmed

    def probe(self) -> None:
        self.transport.run([self._port_argument, "--summary"])

    def prepare(self) -> None:
        # DSLR settings and optical zoom remain camera-controlled, as in Pi Scan 1.5.
        self.probe()

    def autofocus_and_lock(self) -> bool:
        # Many gPhoto cameras cannot retain a remote focus lock. Capture performs AF.
        self._focus_confirmed = False
        self.probe()
        self._focus_confirmed = True
        return True

    def capture(self, destination_base: Path) -> Sequence[Path]:
        destination_base.parent.mkdir(parents=True, exist_ok=True)
        before = set(destination_base.parent.glob(destination_base.name + ".*"))
        template = str(destination_base) + ".%C"
        self.transport.run(
            [
                self._port_argument,
                "--capture-image-and-download",
                "--no-keep",
                "--force-overwrite",
                f"--filename={template}",
            ]
        )
        created = sorted(
            (
                path
                for path in destination_base.parent.glob(destination_base.name + ".*")
                if path not in before and path.suffix.lower() in CAPTURE_IMAGE_SUFFIXES
            ),
            key=lambda path: path.suffix.lower(),
        )
        if not created:
            raise GphotoCaptureError(
                "gphoto2 reported success but produced no supported image files"
            )
        return created

    @property
    def _port_argument(self) -> str:
        return f"--port={self.device.port}"
