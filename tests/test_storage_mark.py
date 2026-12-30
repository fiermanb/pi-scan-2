from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pi_scan.storage import (
    FakeRemovableStorage,
    StorageError,
    StorageExchanged,
    StorageMark,
    StorageVolume,
)


class StorageMarkTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "session.txt"
        self.mark = StorageMark(self.path)

    def test_only_the_last_start_is_recognised(self) -> None:
        self.assertFalse(self.mark.is_present())
        self.mark.write()
        self.assertTrue(self.mark.is_present())
        StorageMark(self.path).write()
        self.assertFalse(self.mark.is_present())

    def test_a_disk_with_another_file_of_that_name_is_not_the_marked_one(self) -> None:
        self.mark.write()
        written = self.path.read_bytes()
        for contents in (b"", b"\xff\xfe\x00", written[:-2], written + b"more", b"x" * 100_000):
            with self.subTest(contents=contents[:10]):
                self.path.write_bytes(contents)
                self.assertFalse(self.mark.is_present())

    def test_the_mark_is_on_the_disk_before_the_session_begins(self) -> None:
        calls = []
        with (
            patch("pi_scan.storage.mark.sync_file", side_effect=calls.append),
            patch("pi_scan.storage.mark.sync_directory", side_effect=calls.append),
        ):
            self.mark.write()
        self.assertEqual(calls, [self.path, self.path.parent])

    def test_a_disk_that_cannot_be_marked_is_a_storage_failure(self) -> None:
        with self.assertRaisesRegex(StorageError, "could not mark"):
            StorageMark(self.path.parent / "absent" / "session.txt").write()

    def test_the_marked_disk_is_accepted_without_a_search(self) -> None:
        self.mark.write()
        with patch.object(FakeRemovableStorage, "discover", side_effect=AssertionError):
            self.mark.require(FakeRemovableStorage())

    def test_an_absent_disk_and_another_disk_are_told_apart(self) -> None:
        with self.assertRaisesRegex(StorageError, "is not inserted") as raised:
            self.mark.require(FakeRemovableStorage())
        self.assertNotIsInstance(raised.exception, StorageExchanged)
        other = StorageVolume(Path("/dev/fake1"), "vfat", mount_points=(self.path.parent,))
        with self.assertRaises(StorageExchanged):
            self.mark.require(FakeRemovableStorage([other]))

    def test_a_disk_that_is_not_mounted_yet_is_mounted_first(self) -> None:
        mark = self.mark

        class PutBack(FakeRemovableStorage):
            def mount(self, volume):
                mark.write()
                return super().mount(volume)

        storage = PutBack([StorageVolume(Path("/dev/fake1"), "vfat")])
        mark.require(storage)
        self.assertTrue(all(volume.mounted for volume in storage.discover()))

    def test_a_disk_that_cannot_be_mounted_is_not_taken_for_another_one(self) -> None:
        class Damaged(FakeRemovableStorage):
            def mount(self, volume):
                raise StorageError("wrong fs type")

        with self.assertRaisesRegex(StorageError, "wrong fs type") as raised:
            self.mark.require(Damaged([StorageVolume(Path("/dev/fake1"), "vfat")]))
        self.assertNotIsInstance(raised.exception, StorageExchanged)
