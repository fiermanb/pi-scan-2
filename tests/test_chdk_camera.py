from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pi_scan.cameras.chdk.camera import (
    ChdkCamera,
    ChdkCaptureSettings,
    calculate_zoom_step,
    capture_settings_from_legacy,
    parse_remote_integer,
    quote_cli_argument,
)
from pi_scan.cameras.chdk.errors import (
    ChdkCaptureError,
    ChdkCommandError,
    ChdkDiagnosticError,
    ChdkProcessFailure,
)
from pi_scan.cameras.chdk.models import ChdkDevice
from pi_scan.cameras.chdk.transport import ChdkProcessResult
from pi_scan.domain.configuration import CameraConfiguration


class RecordingTransport:
    def __init__(
        self,
        *,
        create_suffixes: tuple[str, ...] = (".JPG",),
        stdout: str = "",
    ) -> None:
        self.calls = []
        self.create_suffixes = create_suffixes
        self.stdout = stdout

    def run(self, commands, *, connection=None):
        self.calls.append((commands, connection))
        if commands and commands[-1].startswith("rs "):
            quoted_path = commands[-1].split('"')[1]
            base = Path(quoted_path)
            for suffix in self.create_suffixes:
                base.with_name(base.name + suffix).write_bytes(b"camera-data")
        return ChdkProcessResult(("chdkptp",), self.stdout, "")


class LensTransport(RecordingTransport):
    """A camera that refuses to extend its lens a number of times."""

    def __init__(self, *, refusals: int = 0, found: bool = True) -> None:
        super().__init__(stdout="1:return:10")
        self.refusals = refusals
        self.found = found

    def run(self, commands, *, connection=None):
        result = super().run(commands, connection=connection)
        if commands == ["rec"] and self.refusals:
            self.refusals -= 1
            raise ChdkCommandError("refused", ChdkProcessFailure(("rec",), 1, "", ""))
        if "get_focus_ok" in commands[0]:
            return ChdkProcessResult((), f"1:return:{int(self.found)}", "")
        return result


def make_device() -> ChdkDevice:
    return ChdkDevice(
        index=1,
        model="Canon PowerShot A2500",
        bus="bus-0",
        device="device-1",
        vendor_id="0x4a9",
        product_id="0x3259",
        serial_number="serial-1",
        status="",
    )


class ChdkCameraTests(TestCase):
    def test_downloads_romlog_atomically_and_cleans_camera_file(self) -> None:
        class RomlogTransport(RecordingTransport):
            def run(self, commands, *, connection=None):
                self.calls.append((commands, connection))
                if commands[0].startswith("d ROMLOG.LOG "):
                    target = Path(commands[0].split('"')[1])
                    target.write_bytes(b"camera crash log")
                return ChdkProcessResult(("chdkptp",), "", "")

        transport = RomlogTransport()
        camera = ChdkCamera(make_device(), transport)
        flushed = []
        with (
            TemporaryDirectory() as directory,
            patch("pi_scan.cameras.chdk.camera.sync_file", side_effect=flushed.append),
            patch("pi_scan.cameras.chdk.camera.sync_directory", side_effect=flushed.append),
        ):
            target = Path(directory) / "debug" / "odd-rom.log"
            self.assertEqual(camera.download_romlog(target), target)
            self.assertEqual(flushed[1:], [target, target.parent])
            self.assertEqual(target.read_bytes(), b"camera crash log")
            self.assertEqual(
                [path for path in target.parent.iterdir() if path.name.startswith(".")],
                [],
            )
        self.assertIn("GetLogToFile", transport.calls[0][0][0])
        self.assertTrue(transport.calls[-1][0][0].startswith("=if os.stat"))

    def test_romlog_success_without_downloaded_file_is_typed_error(self) -> None:
        camera = ChdkCamera(make_device(), RecordingTransport())
        with TemporaryDirectory() as directory, self.assertRaises(ChdkDiagnosticError):
            camera.download_romlog(Path(directory) / "rom.log")

    def test_romlog_cleanup_failure_does_not_mask_download_failure(self) -> None:
        class FailingCleanupTransport(RecordingTransport):
            def run(self, commands, *, connection=None):
                if commands[0].startswith("=if os.stat"):
                    raise RuntimeError("camera cleanup failed")
                return super().run(commands, connection=connection)

        camera = ChdkCamera(make_device(), FailingCleanupTransport())
        with (
            TemporaryDirectory() as directory,
            self.assertRaisesRegex(ChdkDiagnosticError, "produced no camera ROM log"),
        ):
            camera.download_romlog(Path(directory) / "rom.log")

    def test_remote_capture_uses_documented_remoteshoot_command(self) -> None:
        transport = RecordingTransport()
        camera = ChdkCamera(make_device(), transport)
        with TemporaryDirectory() as directory:
            outputs = camera.capture(Path(directory) / "even")

        self.assertEqual(outputs[0].suffix, ".JPG")
        commands, connection = transport.calls[0]
        self.assertEqual(commands[0], "rec")
        # Pi Scan 1.5 passed svm = util.iso_to_sv96(100), which is 480 in APEX96.
        self.assertIn("-jpg -tv=1/15 -svm=480", commands[1])
        self.assertEqual(connection, make_device().connection)

    def test_can_request_jpeg_and_dng(self) -> None:
        transport = RecordingTransport(create_suffixes=(".JPG", ".DNG"))
        camera = ChdkCamera(
            make_device(),
            transport,
            settings=ChdkCaptureSettings(download_dng=True),
        )
        with TemporaryDirectory() as directory:
            outputs = camera.capture(Path(directory) / "odd")
        self.assertEqual({path.suffix for path in outputs}, {".JPG", ".DNG"})
        self.assertIn("-dng", transport.calls[0][0][1])

    def test_success_without_output_is_an_error(self) -> None:
        camera = ChdkCamera(make_device(), RecordingTransport(create_suffixes=()))
        with TemporaryDirectory() as directory, self.assertRaises(ChdkCaptureError):
            camera.capture(Path(directory) / "odd")

    def test_focus_and_zoom_are_scoped_to_selected_device(self) -> None:
        transport = RecordingTransport()
        camera = ChdkCamera(make_device(), transport)
        camera.set_focus_lock(True)
        camera.set_zoom(7)
        self.assertEqual(transport.calls[0][0], ["=set_aflock(1); return true"])
        self.assertEqual(transport.calls[1][0], ["=set_zoom(7); return get_zoom()"])

    def test_prepare_applies_legacy_chdk_settings(self) -> None:
        transport = RecordingTransport(stdout="1:return:10\n")
        camera = ChdkCamera(make_device(), transport)
        step = camera.prepare()
        self.assertEqual(step, 4)
        self.assertEqual(transport.calls[0][0], ["rec", "=return get_zoom_steps()"])
        preparation_script = transport.calls[1][0][0]
        self.assertIn("set_capture_mode(2)", preparation_script)
        self.assertIn("set_zoom(4)", preparation_script)
        self.assertIn("set_nd_filter(2)", preparation_script)
        self.assertIn("set_prop(props.WB_MODE,0)", preparation_script)
        self.assertIn("set_prop(props.FLASH_MODE,2)", preparation_script)
        # The lens follows a new zoom only while its focus is not locked.
        released = preparation_script.index("set_aflock(0)")
        self.assertLess(released, preparation_script.index("set_zoom(4)"))

    def test_each_white_balance_has_the_value_of_the_model(self) -> None:
        # The IXUS 160 counts one further than the other models from tungsten on.
        others, ixus_160 = "0x3259", "0x32aa"
        for name, expected in (
            ("auto", (0, 0)),
            ("daylight", (1, 1)),
            ("tungsten", (3, 4)),
            ("fluorescent", (4, 5)),
        ):
            for product_id, value in zip((others, ixus_160), expected, strict=True):
                with self.subTest(name=name, product_id=product_id):
                    transport = RecordingTransport(stdout="1:return:10\n")
                    device = replace(make_device(), product_id=product_id)
                    ChdkCamera(device, transport, white_balance=name).prepare()
                    self.assertIn(f"set_prop(props.WB_MODE,{value});", transport.calls[1][0][0])
        with self.assertRaisesRegex(ValueError, "unknown white balance: 'warm'"):
            ChdkCamera(make_device(), RecordingTransport(), white_balance="warm")

    def test_the_camera_tells_whether_it_could_focus_and_is_locked_anyway(self) -> None:
        for found in (True, False):
            with self.subTest(found=found):
                camera = ChdkCamera(make_device(), LensTransport(found=found))
                self.assertIs(camera.autofocus_and_lock(), found)
                self.assertTrue(camera.holds_focus)

    def test_autofocus_locks_after_half_press(self) -> None:
        transport = RecordingTransport(stdout="1:return:1")
        ChdkCamera(make_device(), transport).autofocus_and_lock()
        command = transport.calls[-1][0][0]
        self.assertIn("set_aflock(0)", command)
        steps = [
            "press('shoot_half')",
            "until get_shooting() or waited>=5000",
            # The camera answers this only while the button is half pressed.
            "get_focus_ok()",
            "if ready then set_aflock(1)",
            "release('shoot_half')",
            "if not ready then error(",
            "return found and 1 or 0",
        ]
        places = [command.index(step) for step in steps]
        self.assertEqual(places, sorted(places))

    def test_the_lens_is_retracted_and_extended_before_autofocus(self) -> None:
        transport = LensTransport()
        camera = ChdkCamera(make_device(), transport, settings=ChdkCaptureSettings(zoom="6"))
        camera.autofocus_and_lock()
        play, wait, extend, query, setup, focus = (commands for commands, _ in transport.calls)
        self.assertEqual(play, ["play"])
        self.assertIn("sleep(3000)", wait[0])
        self.assertIn("while get_zoom()~=0 and waited<8000", wait[0])
        self.assertEqual(extend, ["rec"])
        # The lens comes out at its widest zoom, and has to go to the chosen one again.
        self.assertIn("=return get_zoom_steps()", query)
        self.assertIn(f"set_zoom({calculate_zoom_step(10, '6')})", setup[0])
        self.assertIn("press('shoot_half')", focus[0])
        self.assertEqual(
            {connection for _, connection in transport.calls}, {make_device().connection}
        )

    def test_a_lens_that_is_still_moving_is_extended_later(self) -> None:
        with patch("pi_scan.cameras.chdk.camera.sleep") as sleep:
            transport = LensTransport(refusals=2)
            self.assertTrue(ChdkCamera(make_device(), transport).autofocus_and_lock())
            self.assertEqual(sleep.call_count, 2)
            transport = LensTransport(refusals=3)
            camera = ChdkCamera(make_device(), transport)
            with self.assertRaises(ChdkCommandError):
                camera.autofocus_and_lock()
        self.assertFalse(camera.holds_focus)
        self.assertEqual(transport.calls[-1][0], ["rec"])

    def focused_camera(self, transport=None) -> ChdkCamera:
        camera = ChdkCamera(make_device(), transport or RecordingTransport(stdout="1:return:9"))
        self.assertFalse(camera.holds_focus)
        camera.autofocus_and_lock()
        self.assertTrue(camera.holds_focus)
        return camera

    def test_the_focus_holds_for_the_zoom_at_which_it_was_locked(self) -> None:
        camera = self.focused_camera()
        for settings, held in (
            (ChdkCaptureSettings(shutter="1/30"), True),
            (ChdkCaptureSettings(zoom="6"), False),
            (ChdkCaptureSettings(), True),
        ):
            with self.subTest(settings=settings):
                camera.configure(settings)
                self.assertEqual(camera.holds_focus, held)

    def test_what_moves_or_releases_the_lens_ends_the_focus(self) -> None:
        class LostTransport(RecordingTransport):
            lost = False

            def __init__(self):
                super().__init__(stdout="1:return:1")

            def run(self, commands, *, connection=None):
                if self.lost:
                    raise ChdkCaptureError("camera disconnected")
                return super().run(commands, connection=connection)

        for name, action in (
            ("prepare", lambda camera: camera.prepare()),
            ("zoom", lambda camera: camera.set_zoom(3)),
            ("release", lambda camera: camera.set_focus_lock(False)),
            ("power off", lambda camera: camera.power_off()),
        ):
            with self.subTest(name=name):
                camera = self.focused_camera()
                action(camera)
                self.assertFalse(camera.holds_focus)
        # A command can have reached the camera although no answer came back.
        for name, action in (
            ("focus", lambda camera: camera.autofocus_and_lock()),
            ("power off", lambda camera: camera.power_off()),
        ):
            with self.subTest(lost_during=name):
                transport = LostTransport()
                camera = self.focused_camera(transport)
                transport.lost = True
                with self.assertRaises(ChdkCaptureError):
                    action(camera)
                self.assertFalse(camera.holds_focus)

    def test_the_focus_goes_on_with_the_same_connection_only(self) -> None:
        earlier = self.focused_camera()
        device = make_device()
        for name, later, held in (
            ("same", ChdkCamera(device, RecordingTransport()), True),
            # A search numbers the cameras in the order in which it finds them.
            ("order", ChdkCamera(replace(device, index=2), RecordingTransport()), True),
            ("back", ChdkCamera(replace(device, device="device-7"), earlier.transport), False),
            ("socket", ChdkCamera(replace(device, bus="bus-1"), earlier.transport), False),
        ):
            with self.subTest(name=name):
                later.continue_from(earlier)
                self.assertEqual(later.holds_focus, held)
        later = ChdkCamera(
            device, earlier.transport, settings=ChdkCaptureSettings(zoom="6", shutter="1/30")
        )
        later.continue_from(earlier)
        self.assertFalse(later.holds_focus)
        later.continue_from(object())
        self.assertFalse(later.holds_focus)

    def test_migrated_settings_feed_chdk_capture(self) -> None:
        settings = capture_settings_from_legacy(CameraConfiguration(zoom="7.5", shutter="1/30"))
        self.assertEqual(settings.zoom, "7.5")
        self.assertEqual(settings.shutter, "1/30")

    def test_settings_can_be_replaced_before_preparation(self) -> None:
        camera = ChdkCamera(make_device(), RecordingTransport())
        camera.configure(ChdkCaptureSettings(zoom="8", shutter="1/30"))
        self.assertEqual((camera.settings.zoom, camera.settings.shutter), ("8", "1/30"))

    def test_parses_documented_remote_integer_result(self) -> None:
        self.assertEqual(parse_remote_integer("1:return:number:42\n"), 42)
        self.assertEqual(calculate_zoom_step(10, "Max Zoom"), 9)
        self.assertEqual(calculate_zoom_step(10, "Min Zoom"), 0)

    def test_cli_quoting_rejects_control_characters(self) -> None:
        self.assertEqual(quote_cli_argument("a path"), '"a path"')
        with self.assertRaises(ValueError):
            quote_cli_argument("bad\npath")
