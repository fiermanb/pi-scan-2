"""The sides of the cameras, remembered by the scanner itself.

The cameras stay in the scanner while the scan media change, so their sides do not depend
on what the media say.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import cast
from uuid import uuid4

from pi_scan.domain.configuration import CameraSide
from pi_scan.durability import sync_directory, sync_file


def default_sides_path() -> Path:
    """The file of the account that runs Pi Scan, where programs keep their state."""
    chosen = Path(os.environ.get("XDG_STATE_HOME", ""))
    state = chosen if chosen.is_absolute() else Path.home() / ".local" / "state"
    return state / "pi-scan" / "camera-sides.json"


class SavedSides:
    """The serial number of the camera on each side, in a file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[CameraSide, str] | None:
        """The camera of each side, or nothing when none were saved yet."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        raw = cast(object, json.loads(text))
        sides = cast(dict[object, object], raw) if isinstance(raw, dict) else {}
        even, odd = sides.get("even"), sides.get("odd")
        if not (isinstance(even, str) and isinstance(odd, str) and even and odd and even != odd):
            raise ValueError(f"{self.path} does not name two cameras")
        return {CameraSide.EVEN: even, CameraSide.ODD: odd}

    def save(self, sides: Mapping[CameraSide, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.tmp-{uuid4().hex}")
        text = json.dumps({side.value: identifier for side, identifier in sides.items()})
        try:
            temporary.write_text(text + "\n", encoding="utf-8", newline="\n")
            sync_file(temporary)
            os.replace(temporary, self.path)
            sync_directory(self.path.parent)
        finally:
            temporary.unlink(missing_ok=True)
