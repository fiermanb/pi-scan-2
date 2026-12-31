"""Transactional coordination of an even/odd camera capture pair."""

import os
import shutil
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from pi_scan.cameras.base import CAPTURE_IMAGE_SUFFIXES, Camera
from pi_scan.durability import sync_directory, sync_file
from pi_scan.orientation import TURNS, TurnError, turn

_PHOTOGRAPHED_INTERVAL_SECONDS = 0.05


class CapturePairError(RuntimeError):
    """Raised when a pair cannot be captured and committed completely."""

    def __init__(
        self,
        message: str,
        failures: dict[str, Exception] | None = None,
        *,
        recovery_directory: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.failures = failures or {}
        self.recovery_directory = recovery_directory


@dataclass(frozen=True, slots=True)
class CapturePairResult:
    even_page: int
    odd_page: int
    even_files: tuple[Path, ...]
    odd_files: tuple[Path, ...]
    # The sides whose photographs are stored as the camera delivered them, with the reason.
    not_turned: dict[str, Exception] = field(default_factory=dict[str, Exception])


class CaptureCoordinator:
    """Capture both pages concurrently and publish the pair as one transaction."""

    def __init__(
        self,
        even_camera: Camera,
        odd_camera: Camera,
        *,
        file_sync: Callable[[Path], None] | None = None,
        directory_sync: Callable[[Path], None] | None = None,
    ) -> None:
        self.even_camera = even_camera
        self.odd_camera = odd_camera
        self._file_sync = file_sync or sync_file
        self._directory_sync = directory_sync or sync_directory

    def capture_pair(
        self,
        image_directory: Path,
        even_page: int,
        *,
        photographed: Callable[[], None] | None = None,
    ) -> CapturePairResult:
        """Capture two pages. `photographed` is called once, when both exposures are over.

        From then on the pages can be turned, while the photographs are still being stored.
        """
        if even_page < 0 or even_page % 2:
            raise ValueError("even_page must be a non-negative even number")

        if not image_directory.is_dir():
            image_directory.mkdir(parents=True, exist_ok=True)
            self._directory_sync(image_directory.parent)
        staging = image_directory / f".pi-scan-capture-{uuid4().hex}"
        staging.mkdir()
        cameras = {"even": self.even_camera, "odd": self.odd_camera}

        preserve_staging = False
        try:
            # The photographs arrive and are turned on the scanner itself, so that each is
            # written to the scan disk only once.
            with TemporaryDirectory(prefix="pi-scan-") as folder:
                received = Path(folder)
                captures = self._receive(cameras, received, photographed or (lambda: None))
                not_turned = self._turn_upright(captures)
                targets = {
                    "even": self._targets(captures["even"], image_directory, even_page),
                    "odd": self._targets(captures["odd"], image_directory, even_page + 1),
                }
                self._commit(tuple(targets["even"] + targets["odd"]), staging)
            return CapturePairResult(
                even_page=even_page,
                odd_page=even_page + 1,
                even_files=tuple(target for _, target in targets["even"]),
                odd_files=tuple(target for _, target in targets["odd"]),
                not_turned=not_turned,
            )
        except CapturePairError as error:
            preserve_staging = error.recovery_directory is not None
            raise
        finally:
            if not preserve_staging:
                shutil.rmtree(staging, ignore_errors=True)
                # On a FAT file system the staging folder still names the published files
                # until its removal is on the disk.
                with suppress(OSError):
                    self._directory_sync(image_directory)

    def _receive(
        self, cameras: dict[str, Camera], folder: Path, photographed: Callable[[], None]
    ) -> dict[str, Sequence[Path]]:
        captures: dict[str, Sequence[Path]] = {}
        failures: dict[str, Exception] = {}
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="pi-scan-camera") as executor:
            futures = {
                executor.submit(camera.capture, folder / side): side
                for side, camera in cameras.items()
            }
            waiting = set(futures)
            reported = False
            while waiting:
                _, waiting = wait(waiting, timeout=_PHOTOGRAPHED_INTERVAL_SECONDS)
                if not reported and all(
                    _is_photographed(future, folder / side) for future, side in futures.items()
                ):
                    reported = True
                    # A message that fails must not cost the pages.
                    with suppress(Exception):
                        photographed()
            for future, side in futures.items():
                try:
                    captures[side] = future.result()
                except Exception as error:
                    failures[side] = error

        if failures:
            raise CapturePairError("one or more cameras failed", failures)
        for side, paths in captures.items():
            self._validate_artifacts(side, folder / side, paths)
        return captures

    @staticmethod
    def _turn_upright(captures: dict[str, Sequence[Path]]) -> dict[str, Exception]:
        """Turn both pages. One that cannot be turned is better than none."""
        failures: dict[str, Exception] = {}
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="pi-scan-turn") as executor:
            turned = {
                side: executor.submit(turn, path, TURNS[side])
                for side, paths in captures.items()
                for path in paths
                if _published_suffix(path) == ".jpg"
            }
            for side, future in turned.items():
                try:
                    future.result()
                except TurnError as error:
                    failures[side] = error
        return failures

    @staticmethod
    def _validate_artifacts(side: str, base: Path, paths: Sequence[Path]) -> None:
        if not paths:
            raise CapturePairError(f"{side} camera returned no files")
        unsupported = [
            path.suffix for path in paths if path.suffix.lower() not in CAPTURE_IMAGE_SUFFIXES
        ]
        if unsupported:
            raise CapturePairError(
                f"{side} camera returned unsupported file type: {unsupported[0] or '<none>'}"
            )
        suffixes = [_published_suffix(path) for path in paths]
        if ".jpg" not in suffixes:
            raise CapturePairError(f"{side} camera returned no JPEG image")
        if len(set(suffixes)) != len(suffixes):
            raise CapturePairError(f"{side} camera returned duplicate file types")
        if len(set(paths)) != len(paths):
            raise CapturePairError(f"{side} camera returned duplicate files")
        for path in paths:
            if path.parent != base.parent or not path.name.startswith(base.name + "."):
                raise CapturePairError(f"{side} camera returned an unexpected path: {path}")
            if path.is_symlink():
                raise CapturePairError(f"{side} camera returned a symbolic link: {path}")
            if not path.is_file() or path.stat().st_size == 0:
                raise CapturePairError(f"{side} camera returned an empty or missing file: {path}")

    @staticmethod
    def _targets(paths: Sequence[Path], output: Path, page: int) -> list[tuple[Path, Path]]:
        return [(path, output / f"{page:04d}{_published_suffix(path)}") for path in paths]

    def _commit(self, files: tuple[tuple[Path, Path], ...], staging: Path) -> None:
        image_directory = files[0][1].parent
        backup_directory = staging / "backups"
        backups: list[tuple[Path, Path]] = []
        committed: list[Path] = []
        try:
            backup_directory.mkdir()
            staged = [(staging / source.name, target) for source, target in files]
            for (source, _), (copy, _) in zip(files, staged, strict=True):
                shutil.copyfile(source, copy)
                self._file_sync(copy)
            for _, target in files:
                if target.exists():
                    backup = backup_directory / f"{len(backups)}-{target.name}"
                    os.replace(target, backup)
                    backups.append((backup, target))
            if backups:
                # The old pages are complete on the disk before new ones take their places.
                for backup, _ in backups:
                    self._file_sync(backup)
                for directory in (backup_directory, staging, image_directory):
                    self._directory_sync(directory)
            for copy, target in staged:
                os.replace(copy, target)
                committed.append(target)
            for target in committed:
                self._file_sync(target)
            self._directory_sync(image_directory)
        except BaseException as error:
            rollback_failures: dict[str, Exception] = {}
            for target in reversed(committed):
                try:
                    target.unlink(missing_ok=True)
                except OSError as rollback_error:
                    rollback_failures[f"remove:{target.name}"] = rollback_error
            for backup, target in reversed(backups):
                try:
                    os.replace(backup, target)
                except OSError as rollback_error:
                    rollback_failures[f"restore:{target.name}"] = rollback_error
                else:
                    with suppress(OSError):
                        self._file_sync(target)
            with suppress(OSError):
                self._directory_sync(image_directory)
            if rollback_failures:
                raise CapturePairError(
                    f"failed to commit captured files and rollback was incomplete; "
                    f"recovery files preserved at {staging}: {error}",
                    rollback_failures,
                    recovery_directory=staging,
                ) from error
            raise CapturePairError(f"failed to commit captured files: {error}") from error


def _is_photographed(capture: Future[Sequence[Path]], base: Path) -> bool:
    """Whether a camera has finished the exposure of its page.

    A camera delivers the first part of a file only after the exposure.
    """
    if capture.done():
        return capture.exception() is None
    return any(base.parent.glob(f"{base.name}.*"))


def _published_suffix(path: Path) -> str:
    suffix = path.suffix.lower()
    return ".jpg" if suffix == ".jpeg" else suffix
