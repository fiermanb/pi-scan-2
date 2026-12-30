"""The words of the camera programs behind a failure, and the settings of the scanner."""

import os
import subprocess
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from pi_scan.appliance import HardwareApplication
from pi_scan.cameras.chdk.errors import ChdkCommandError, ChdkProcessFailure
from pi_scan.cameras.chdk.transport import ChdkPtpTransport
from pi_scan.cameras.gphoto import GphotoTransport
from pi_scan.domain.session import CameraSide, SessionOperationError
from pi_scan.events import program_output
from pi_scan.simulator import create_simulator
from pi_scan.ui.kivy_app import (
    main,
    select_camera_errors,
    select_pedal,
    select_white_balance,
)


def chdk_error(stderr: str, stdout: str = "connected: Canon\n") -> ChdkCommandError:
    failure = ChdkProcessFailure(("chdkptp",), 1, stdout, stderr)
    return ChdkCommandError("chdkptp exited with status 1", failure)


class ProgramOutputTests(TestCase):
    def test_the_error_stream_is_put_on_one_line(self) -> None:
        self.assertEqual(
            program_output(chdk_error("ERROR: native calls disabled\nuser code: 1\n\n")),
            {"program_output": "ERROR: native calls disabled user code: 1"},
        )

    def test_the_other_stream_is_used_when_the_error_stream_is_empty(self) -> None:
        self.assertEqual(
            program_output(chdk_error(" \n", "no lens\n")), {"program_output": "no lens"}
        )

    def test_an_error_without_a_program_adds_nothing(self) -> None:
        self.assertEqual(program_output(RuntimeError("camera not found")), {})
        self.assertEqual(program_output(chdk_error("", "")), {})

    def test_cameras_are_named_and_share_the_same_words(self) -> None:
        same = {CameraSide.EVEN: chdk_error("no lens"), CameraSide.ODD: chdk_error("no lens")}
        self.assertEqual(
            program_output(RuntimeError("both"), same), {"program_output": "even, odd: no lens"}
        )
        other = {
            CameraSide.EVEN: chdk_error("no lens"),
            CameraSide.ODD: chdk_error("no card"),
        }
        self.assertEqual(
            program_output(RuntimeError("both"), other),
            {"program_output": "even: no lens; odd: no card"},
        )
        one = {CameraSide.EVEN: RuntimeError("not found"), CameraSide.ODD: chdk_error("no card")}
        self.assertEqual(
            program_output(RuntimeError("both"), one), {"program_output": "odd: no card"}
        )

    def test_a_failed_operation_reports_them(self) -> None:
        events = []
        application = create_simulator(Path("unused"), event_sink=events.append)
        failures: dict[CameraSide, Exception] = {CameraSide.ODD: chdk_error("no lens")}
        for error, words in (
            (SessionOperationError("prepare", failures), "odd: no lens"),
            (chdk_error("no lens"), "no lens"),
        ):
            application.report_failure("prepare", error)
            self.assertEqual(events[-1].details["program_output"], words)
        application.report_failure("prepare", RuntimeError("no answer"))
        self.assertNotIn("program_output", events[-1].details)

    def test_a_failed_start_and_a_gphoto_warning_report_them(self) -> None:
        events = []
        appliance = HardwareApplication(
            None,  # type: ignore[arg-type]
            gphoto_transport=GphotoTransport(),
            event_sink=events.append,
        )
        with self.assertRaises(ChdkCommandError), appliance._failure_reported("initialize"):
            raise chdk_error("no usb")
        self.assertEqual(events[-1].details["program_output"], "no usb")
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "", "no port\n")
            with self.assertRaises(ChdkCommandError) as raised:
                ChdkPtpTransport().run(["list"])
        self.assertEqual(program_output(raised.exception), {"program_output": "no port"})


class PedalSettingTests(TestCase):
    def test_the_pedal_is_used_unless_the_setting_or_the_option_switches_it_off(self) -> None:
        self.assertTrue(select_pedal(None))
        for arguments, value, used in (
            ([], "", True),
            ([], "on", True),
            ([], "off", False),
            (["--no-gpio"], "on", False),
            (["--no-gpio"], "off", False),
        ):
            with (
                self.subTest(arguments=arguments, value=value),
                patch.dict(os.environ, {"PI_SCAN_PEDAL": value}),
                patch("pi_scan.ui.kivy_app.create_app") as create,
            ):
                self.assertEqual(main(arguments), 0)
                self.assertIs(create.call_args.kwargs["enable_gpio"], used)

    def test_a_wrong_value_is_named(self) -> None:
        with self.assertRaisesRegex(ValueError, "pedal setting 'no'; expected one of off, on"):
            select_pedal("no")


class WhiteBalanceSettingTests(TestCase):
    def test_the_camera_chooses_the_colours_unless_the_setting_does(self) -> None:
        self.assertEqual(select_white_balance(None), "auto")
        for value, chosen in (
            ("", "auto"),
            ("auto", "auto"),
            ("daylight", "daylight"),
            ("tungsten", "tungsten"),
            ("fluorescent", "fluorescent"),
        ):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"PI_SCAN_WHITE_BALANCE": value}),
                patch("pi_scan.ui.kivy_app.create_app") as create,
            ):
                self.assertEqual(main([]), 0)
                self.assertEqual(create.call_args.kwargs["white_balance"], chosen)

    def test_a_wrong_value_is_named(self) -> None:
        with self.assertRaisesRegex(ValueError, "white balance setting 'warm'; expected one of"):
            select_white_balance("warm")


class CameraErrorsSettingTests(TestCase):
    def test_the_words_are_shown_unless_the_setting_hides_them(self) -> None:
        for name, shown in ((None, True), ("", True), ("show", True), ("hide", False)):
            with self.subTest(name=name):
                self.assertIs(select_camera_errors(name), shown)

    def test_the_option_goes_before_the_environment(self) -> None:
        for arguments, environment, shown in (
            ([], {}, True),
            ([], {"PI_SCAN_CAMERA_ERRORS": "hide"}, False),
            (["--camera-errors", "show"], {"PI_SCAN_CAMERA_ERRORS": "hide"}, True),
            (["--camera-errors", "hide"], {}, False),
        ):
            clean = {k: v for k, v in os.environ.items() if k != "PI_SCAN_CAMERA_ERRORS"}
            with (
                self.subTest(arguments=arguments, environment=environment),
                patch.dict(os.environ, clean | environment, clear=True),
                patch("pi_scan.ui.kivy_app.create_app") as create,
            ):
                self.assertEqual(main(arguments), 0)
                self.assertIs(create.call_args.kwargs["show_program_output"], shown)

    def test_a_wrong_value_is_named(self) -> None:
        with (
            patch.dict(os.environ, {"PI_SCAN_CAMERA_ERRORS": "no"}),
            patch("pi_scan.ui.kivy_app.create_app") as create,
            patch("builtins.print") as shown,
        ):
            self.assertEqual(main([]), 2)
        create.assert_not_called()
        self.assertIn("'no'; expected one of hide, show", str(shown.call_args.args[0]))
