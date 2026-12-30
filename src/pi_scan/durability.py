"""Waiting until files and their names are on the disk itself.

On a FAT file system a rename makes a directory entry for an empty file. The entry receives
the size and the place of the contents when the system writes the metadata of the file, up to
half a minute later. A file is therefore flushed again once it has its final name.
"""

import os
from pathlib import Path


def sync_file(path: Path) -> None:
    """Flush the contents of a file, and the directory entry under its present name."""
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def sync_directory(path: Path) -> None:
    """Flush directory entries on POSIX; Windows has no equivalent directory handle."""
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
