"""One folder on the scan disk for each book."""

import re
from contextlib import suppress
from datetime import date
from pathlib import Path

from pi_scan.durability import sync_directory, sync_file

from .removable import StorageError

_BOOK = re.compile(r"book_(?P<day>\d{4}-\d{2}-\d{2})_(?P<number>\d{2,})")
_OPEN = "open"
_FINISHED = "finished"


class BookFolders:
    """The folders `book_<date>_<number>`, with a note about the last of them.

    A book ends when the operator says so. One that was interrupted, by a restart or by a
    failure, goes on in its own folder. The folder itself is made with the first pages.
    The note is on the scan disk, because two disks can have a book of the same name. It
    names the book before it as well, which stays the last one until the new one has pages.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.note = root / "debug" / "book.txt"

    def begin(self, *, continue_last: bool = False) -> Path:
        """The folder to scan into: that of the unfinished book, or else a new one."""
        last = self._last()
        if continue_last:
            if last is None:
                raise StorageError("there is no last book on this storage")
            name = last[0]
        elif last is not None and last[1] == _OPEN:
            name = last[0]
        else:
            name = self._new_name(date.today())
        try:
            self._write(name, _OPEN)
        except OSError as error:
            raise StorageError(f"could not note the book on the storage: {error}") from error
        return self.root / name

    def finish(self, folder: Path) -> None:
        """Let the next start begin a new book.

        A disk that takes no note keeps the book open. That does not prevent its removal.
        """
        with suppress(OSError):
            # This removes only an empty folder, in which no pair was completed.
            folder.rmdir()
        with suppress(OSError):
            self._write(folder.name, _FINISHED)

    def _write(self, name: str, state: str) -> None:
        last = self._last()
        lines = [f"{name} {state}\n"]
        if last is not None and last[0] != name:
            lines.append(f"{last[0]} {last[1]}\n")
        temporary = self.note.with_suffix(".tmp")
        temporary.write_text("".join(lines), encoding="ascii")
        sync_file(temporary)
        temporary.replace(self.note)
        sync_file(self.note)
        sync_directory(self.note.parent)

    def _last(self) -> tuple[str, str] | None:
        """The name and the state of the last book that has a folder."""
        try:
            lines = self.note.read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
        for line in lines:
            name, _, state = line.partition(" ")
            folder = self.root / name
            if (
                _BOOK.fullmatch(name)
                and state in {_OPEN, _FINISHED}
                and folder.is_dir()
                and not folder.is_symlink()
            ):
                return name, state
        return None

    def _new_name(self, day: date) -> str:
        used = [
            int(match["number"])
            for path in self.root.iterdir()
            if (match := _BOOK.fullmatch(path.name.lower())) and match["day"] == day.isoformat()
        ]
        return f"book_{day.isoformat()}_{max(used, default=0) + 1:02d}"
