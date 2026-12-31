"""Framework-neutral events emitted by the Pi Scan application service."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

type JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


def _empty_details() -> dict[str, JsonValue]:
    return {}


def program_output(
    error: Exception, failures: Mapping[str, Exception] | None = None
) -> dict[str, JsonValue]:
    """The event detail with the words of the camera program behind an error, if there are any.

    The failures of an error that concerns several cameras are given by side. Cameras with the
    same words share them.
    """
    sides: dict[str, list[str]] = {}
    for side, failure in (failures or {"": error}).items():
        words = _words_of(failure)
        if words:
            sides.setdefault(words, []).append(str(side))
    texts = [
        f"{', '.join(named)}: {words}" if any(named) else words for words, named in sides.items()
    ]
    return {"program_output": "; ".join(texts)} if texts else {}


def _words_of(error: Exception) -> str:
    failure = getattr(error, "failure", None)
    for stream in ("stderr", "stdout"):
        words = " ".join(str(getattr(failure, stream, "")).split())
        if words:
            return words
    return ""


class EventKind(StrEnum):
    HARDWARE_WARNING = "hardware_warning"
    STORAGE_STATUS = "storage_status"
    STORAGE_EXCHANGED = "storage_exchanged"
    DISCOVERY_STARTED = "discovery_started"
    CAMERAS_ASSIGNED = "cameras_assigned"
    CAMERA_SETTINGS_CHANGED = "camera_settings_changed"
    TEST_CAPTURE_SUCCEEDED = "test_capture_succeeded"
    DEBUG_LOG_SAVED = "debug_log_saved"
    OPERATION_STARTED = "operation_started"
    STATE_CHANGED = "state_changed"
    PAGES_PHOTOGRAPHED = "pages_photographed"
    CAPTURE_SUCCEEDED = "capture_succeeded"
    UPDATE_AVAILABLE = "update_available"
    UPDATE_APPLIED = "update_applied"
    OPERATION_FAILED = "operation_failed"


@dataclass(frozen=True, slots=True)
class ApplicationEvent:
    kind: EventKind
    message: str
    details: dict[str, JsonValue] = field(default_factory=_empty_details)
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
