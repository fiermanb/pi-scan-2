"""Recognition of the scan disk that a session began with."""

from pathlib import Path
from uuid import uuid4

from pi_scan.durability import sync_directory, sync_file

from .removable import RemovableStorage, StorageError


class StorageExchanged(StorageError):
    """Another scan disk has taken the place of the one that the session began with."""


class StorageMark:
    """A number that a start writes to its scan disk, and that no other disk has.

    A disk with the same name is mounted at the same place, and a copy of a disk has the
    same file-system number, so neither of them tells two disks apart.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._number = uuid4().hex.encode("ascii")

    def write(self) -> None:
        try:
            self.path.write_bytes(self._number + b"\n")
            sync_file(self.path)
            sync_directory(self.path.parent)
        except OSError as error:
            raise StorageError(f"could not mark the removable storage: {error}") from error

    def is_present(self) -> bool:
        try:
            with self.path.open("rb") as stream:
                return stream.read(64).strip() == self._number
        except OSError:
            return False

    def require(self, storage: RemovableStorage) -> None:
        """Make sure that the marked scan disk is in its place."""
        if self.is_present():
            return
        # A disk that has just been put back may not be mounted yet.
        attached = storage.discover()
        for volume in attached:
            if not volume.mounted:
                storage.mount(volume)
        if self.is_present():
            return
        if attached:
            raise StorageExchanged("this is not the storage that Pi Scan began with")
        raise StorageError(
            "the storage that Pi Scan began with is not inserted; "
            "insert it again and repeat the last step"
        )
