from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from pi_scan.cameras.fake import FakeCamera
from pi_scan.domain.capture import CaptureCoordinator, CapturePairError


class DeliveringCamera(FakeCamera):
    """A camera whose file begins to arrive before it is complete."""

    def __init__(self, identifier: str, *, exposed: Event, delivered: Event) -> None:
        super().__init__(identifier)
        self.exposed = exposed
        self.delivered = delivered

    def capture(self, destination_base):
        assert self.exposed.wait(10)
        destination_base.with_name(destination_base.name + ".jpg").write_bytes(b"first part")
        assert self.delivered.wait(10)
        return super().capture(destination_base)


class CaptureCoordinatorTests(TestCase):
    def test_the_photographs_arrive_outside_the_scan_disk(self) -> None:
        places = []

        class NotingCamera(FakeCamera):
            def capture(self, destination_base):
                places.append(destination_base.parent)
                return super().capture(destination_base)

        with TemporaryDirectory() as directory:
            images = Path(directory)
            CaptureCoordinator(NotingCamera("even"), NotingCamera("odd")).capture_pair(images, 0)
            self.assertEqual(
                sorted(path.name for path in images.iterdir()), ["0000.jpg", "0001.jpg"]
            )
            self.assertEqual(len(places), 2)
            for place in places:
                self.assertFalse(place.is_relative_to(images))
                self.assertFalse(place.exists())

    def test_tells_that_both_exposures_are_over_before_the_files_are_complete(self) -> None:
        exposed, delivered = Event(), Event()
        calls = []

        def photographed() -> None:
            calls.append(delivered.is_set())
            delivered.set()

        exposed.set()
        with TemporaryDirectory() as directory:
            CaptureCoordinator(
                DeliveringCamera("even", exposed=exposed, delivered=delivered),
                DeliveringCamera("odd", exposed=exposed, delivered=delivered),
            ).capture_pair(Path(directory), 0, photographed=photographed)
        self.assertEqual(calls, [False])

    def test_waits_for_the_exposure_of_the_other_camera(self) -> None:
        exposed, delivered = Event(), Event()
        delivered.set()
        calls = []

        class LateCamera(DeliveringCamera):
            def capture(self, destination_base):
                # The pages may not be turned while this camera still has to expose.
                self.early = exposed.wait(0.3) or bool(calls)
                exposed.set()
                return super().capture(destination_base)

        late = LateCamera("odd", exposed=exposed, delivered=delivered)
        with TemporaryDirectory() as directory:
            CaptureCoordinator(FakeCamera("even"), late).capture_pair(
                Path(directory), 0, photographed=lambda: calls.append(True)
            )
        self.assertFalse(late.early)
        self.assertEqual(calls, [True])

    def test_a_camera_that_fails_gives_no_sign_to_turn_the_pages(self) -> None:
        calls = []
        with TemporaryDirectory() as directory, self.assertRaises(CapturePairError):
            CaptureCoordinator(
                FakeCamera("even"), FakeCamera("odd", failure=RuntimeError("disconnected"))
            ).capture_pair(Path(directory), 0, photographed=lambda: calls.append(True))
        self.assertEqual(calls, [])

    def test_a_sign_that_cannot_be_given_does_not_cost_the_pages(self) -> None:
        def photographed() -> None:
            raise OSError("no screen")

        with TemporaryDirectory() as directory:
            CaptureCoordinator(FakeCamera("even"), FakeCamera("odd")).capture_pair(
                Path(directory), 0, photographed=photographed
            )
            self.assertTrue((Path(directory) / "0001.jpg").is_file())

    def test_commits_even_and_odd_files(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"even", ".dng": b"even-raw"}),
                FakeCamera("odd", files={".jpg": b"odd", ".dng": b"odd-raw"}),
            )
            result = coordinator.capture_pair(images, 12)
            self.assertEqual((result.even_page, result.odd_page), (12, 13))
            self.assertEqual((images / "0012.jpg").read_bytes(), b"even")
            self.assertEqual((images / "0013.jpg").read_bytes(), b"odd")
            self.assertEqual((images / "0012.dng").read_bytes(), b"even-raw")
            self.assertEqual((images / "0013.dng").read_bytes(), b"odd-raw")

    def test_camera_failure_does_not_publish_half_pair(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            coordinator = CaptureCoordinator(
                FakeCamera("even"), FakeCamera("odd", failure=RuntimeError("disconnected"))
            )
            with self.assertRaises(CapturePairError) as raised:
                coordinator.capture_pair(images, 0)
            self.assertIn("odd", raised.exception.failures)
            self.assertEqual(list(images.iterdir()), [])

    def test_rescan_replaces_existing_pair(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            (images / "0001.jpg").write_bytes(b"old-odd")
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"new-even"}),
                FakeCamera("odd", files={".jpg": b"new-odd"}),
            )
            coordinator.capture_pair(images, 0)
            self.assertEqual((images / "0000.jpg").read_bytes(), b"new-even")
            self.assertEqual((images / "0001.jpg").read_bytes(), b"new-odd")

    def test_camera_extension_case_is_normalized_when_replacing_legacy_pair(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            (images / "0001.jpg").write_bytes(b"old-odd")
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".JPG": b"new-even", ".DNG": b"raw-even"}),
                FakeCamera("odd", files={".JPEG": b"new-odd", ".CR3": b"raw-odd"}),
            )
            result = coordinator.capture_pair(images, 0)
            self.assertEqual(
                {path.name for path in result.even_files},
                {"0000.jpg", "0000.dng"},
            )
            self.assertEqual(
                {path.name for path in result.odd_files},
                {"0001.jpg", "0001.cr3"},
            )
            self.assertEqual((images / "0000.jpg").read_bytes(), b"new-even")
            names = {path.name for path in images.iterdir()}
            self.assertNotIn("0000.JPG", names)
            self.assertNotIn("0001.JPEG", names)

    def test_jpg_and_jpeg_from_one_camera_are_rejected_as_duplicate_types(self) -> None:
        with TemporaryDirectory() as directory:
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"one", ".JPEG": b"two"}),
                FakeCamera("odd"),
            )
            with self.assertRaisesRegex(CapturePairError, "duplicate file types"):
                coordinator.capture_pair(Path(directory), 0)

    def test_rejects_symbolic_link_camera_artifact(self) -> None:
        with TemporaryDirectory() as directory:
            staging = Path(directory)
            artifact = staging / "even.jpg"
            artifact.write_bytes(b"not trusted through a link")
            with (
                patch.object(Path, "is_symlink", return_value=True),
                self.assertRaisesRegex(CapturePairError, "symbolic link"),
            ):
                CaptureCoordinator._validate_artifacts("even", staging / "even", [artifact])

    def test_rejects_unsupported_camera_artifact_type(self) -> None:
        with TemporaryDirectory() as directory:
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"image", ".txt": b"unexpected"}),
                FakeCamera("odd"),
            )
            with self.assertRaisesRegex(CapturePairError, "unsupported file type: .txt"):
                coordinator.capture_pair(Path(directory), 0)

    def test_raw_only_camera_result_does_not_publish_or_advance_pair(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".dng": b"raw-only"}),
                FakeCamera("odd"),
            )
            with self.assertRaisesRegex(CapturePairError, "even camera returned no JPEG"):
                coordinator.capture_pair(images, 0)
            self.assertEqual(list(images.iterdir()), [])

    def test_rejects_odd_start_page(self) -> None:
        coordinator = CaptureCoordinator(FakeCamera("even"), FakeCamera("odd"))
        with TemporaryDirectory() as directory, self.assertRaises(ValueError):
            coordinator.capture_pair(Path(directory), 3)

    def flushes(self, images: Path) -> tuple[CaptureCoordinator, list[tuple[str, list[str]]]]:
        """A coordinator, and what it flushes together with the pages that have their names then."""
        calls: list[tuple[str, list[str]]] = []

        def note(path: Path) -> None:
            name = "staging" if path.name.startswith(".pi-scan-capture-") else path.name
            calls.append(
                (
                    "images" if path == images else name,
                    sorted(
                        "staging" if item.is_dir() else item.read_text()
                        for item in images.iterdir()
                    ),
                )
            )

        coordinator = CaptureCoordinator(
            FakeCamera("even", files={".jpg": b"new-even"}),
            FakeCamera("odd", files={".jpg": b"new-odd"}),
            file_sync=note,
            directory_sync=note,
        )
        return coordinator, calls

    def test_flushes_the_files_again_under_their_final_names(self) -> None:
        # On a FAT file system a renamed file is empty until it is flushed under its new name,
        # and its old name remains until the removal of the staging folder is flushed.
        with TemporaryDirectory() as directory:
            coordinator, calls = self.flushes(Path(directory))
            coordinator.capture_pair(Path(directory), 0)
            published = ["new-even", "new-odd", "staging"]
            self.assertEqual(
                calls,
                [
                    ("even.jpg", ["staging"]),
                    ("odd.jpg", ["staging"]),
                    ("0000.jpg", published),
                    ("0001.jpg", published),
                    ("images", published),
                    ("images", ["new-even", "new-odd"]),
                ],
            )

    def test_flushes_the_old_pages_before_new_ones_take_their_places(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            (images / "0001.jpg").write_bytes(b"old-odd")
            coordinator, calls = self.flushes(images)
            coordinator.capture_pair(images, 0)
            published = ["new-even", "new-odd", "staging"]
            self.assertEqual(
                calls,
                [
                    ("even.jpg", ["old-even", "old-odd", "staging"]),
                    ("odd.jpg", ["old-even", "old-odd", "staging"]),
                    ("0-0000.jpg", ["staging"]),
                    ("1-0001.jpg", ["staging"]),
                    ("backups", ["staging"]),
                    ("staging", ["staging"]),
                    ("images", ["staging"]),
                    ("0000.jpg", published),
                    ("0001.jpg", published),
                    ("images", published),
                    ("images", ["new-even", "new-odd"]),
                ],
            )

    def test_a_page_that_cannot_be_flushed_brings_the_old_pair_back(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            (images / "0001.jpg").write_bytes(b"old-odd")
            restored = []

            def sync(path):
                if path.parent == images:
                    if path.read_bytes() == b"new-odd":
                        raise OSError("input/output error")
                    if path.read_bytes().startswith(b"old"):
                        restored.append(path.name)

            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"new-even"}),
                FakeCamera("odd", files={".jpg": b"new-odd"}),
                file_sync=sync,
                directory_sync=lambda path: None,
            )
            with self.assertRaisesRegex(CapturePairError, "commit.*input/output error"):
                coordinator.capture_pair(images, 0)
            self.assertEqual((images / "0000.jpg").read_bytes(), b"old-even")
            self.assertEqual((images / "0001.jpg").read_bytes(), b"old-odd")
            self.assertEqual(restored, ["0001.jpg", "0000.jpg"])

    def test_a_pair_is_complete_when_only_the_last_flush_fails(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)

            def sync(path):
                if not any(item.is_dir() for item in path.iterdir()):
                    raise OSError("input/output error")

            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"even"}),
                FakeCamera("odd", files={".jpg": b"odd"}),
                file_sync=lambda path: None,
                directory_sync=sync,
            )
            coordinator.capture_pair(images, 0)
            self.assertEqual((images / "0000.jpg").read_bytes(), b"even")
            self.assertEqual((images / "0001.jpg").read_bytes(), b"odd")

    def test_a_disk_that_refuses_the_backup_folder_keeps_the_old_pair(self) -> None:
        real_mkdir = Path.mkdir

        def mkdir(path, *args, **kwargs):
            if path.name == "backups":
                raise OSError("read-only file system")
            real_mkdir(path, *args, **kwargs)

        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            coordinator = CaptureCoordinator(FakeCamera("even"), FakeCamera("odd"))
            with (
                patch.object(Path, "mkdir", mkdir),
                self.assertRaisesRegex(CapturePairError, "read-only file system"),
            ):
                coordinator.capture_pair(images, 0)
            self.assertEqual([path.name for path in images.iterdir()], ["0000.jpg"])
            self.assertEqual((images / "0000.jpg").read_bytes(), b"old-even")

    def test_directory_sync_failure_restores_rescan_backups(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            (images / "0001.jpg").write_bytes(b"old-odd")

            def fail_sync(path):
                raise OSError("media sync failed")

            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"new-even"}),
                FakeCamera("odd", files={".jpg": b"new-odd"}),
                file_sync=lambda path: None,
                directory_sync=fail_sync,
            )
            with self.assertRaisesRegex(CapturePairError, "commit"):
                coordinator.capture_pair(images, 0)
            self.assertEqual((images / "0000.jpg").read_bytes(), b"old-even")
            self.assertEqual((images / "0001.jpg").read_bytes(), b"old-odd")

    def test_incomplete_rollback_preserves_old_files_for_manual_recovery(self) -> None:
        with TemporaryDirectory() as directory:
            images = Path(directory)
            (images / "0000.jpg").write_bytes(b"old-even")
            (images / "0001.jpg").write_bytes(b"old-odd")
            real_replace = __import__("os").replace

            def fail_backup_restore(source, target):
                if Path(source).parent.name == "backups":
                    raise OSError("media stopped accepting directory updates")
                real_replace(source, target)

            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"new-even"}),
                FakeCamera("odd", files={".jpg": b"new-odd"}),
                file_sync=lambda path: None,
                directory_sync=lambda path: (_ for _ in ()).throw(OSError("sync failed")),
            )
            with (
                patch("pi_scan.domain.capture.os.replace", side_effect=fail_backup_restore),
                self.assertRaisesRegex(CapturePairError, "rollback was incomplete") as raised,
            ):
                coordinator.capture_pair(images, 0)

            recovery = raised.exception.recovery_directory
            self.assertIsNotNone(recovery)
            assert recovery is not None
            self.assertTrue(recovery.is_dir())
            self.assertEqual(
                {path.read_bytes() for path in (recovery / "backups").iterdir()},
                {b"old-even", b"old-odd"},
            )
            self.assertEqual(
                set(raised.exception.failures),
                {"restore:0000.jpg", "restore:0001.jpg"},
            )

    def test_rejects_case_variant_duplicate_file_types(self) -> None:
        with TemporaryDirectory() as directory:
            coordinator = CaptureCoordinator(
                FakeCamera("even", files={".jpg": b"one", ".JPG": b"two"}),
                FakeCamera("odd"),
            )
            with self.assertRaisesRegex(CapturePairError, "duplicate file types"):
                coordinator.capture_pair(Path(directory), 0)
