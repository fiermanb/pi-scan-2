import ast
import builtins
import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from pi_scan import __version__
from pi_scan.commands import ApplicationCommand
from pi_scan.input import _PERMISSIONS
from pi_scan.ui.kivy_app import (
    KivyUnavailableError,
    build_parser,
    create_app,
    setting_text,
)
from pi_scan.viewmodel import UiScreen


class KivyBoundaryTests(TestCase):
    def test_cli_reports_version_without_importing_kivy(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            build_parser().parse_args(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(output.getvalue().strip(), f"pi-scan-ui {__version__}")

    def test_module_import_does_not_require_kivy(self) -> None:
        import pi_scan.ui.kivy_app

        self.assertTrue(callable(pi_scan.ui.kivy_app.main))

    def test_application_class_leaves_the_kivy_event_methods_alone(self) -> None:
        # Kivy delivers its own events by calling these methods on the application
        # object, so a method of the same name would receive the calls of the framework.
        import pi_scan.ui.kivy_app

        source = Path(pi_scan.ui.kivy_app.__file__).read_text(encoding="utf-8")
        methods = {
            member.name
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef) and node.name == "PiScanKivyApp"
            for member in node.body
            if isinstance(member, ast.FunctionDef)
        }
        self.assertIn("build", methods)
        self.assertEqual(
            methods
            & {
                "bind",
                "dispatch",
                "dispatch_children",
                "dispatch_generic",
                "events",
                "fbind",
                "funbind",
                "getter",
                "properties",
                "property",
                "setter",
                "unbind",
                "unbind_uid",
            },
            set(),
        )

    def test_previews_keep_their_places_when_they_are_touched(self) -> None:
        # A scatter that accepts a touch follows it, and moves to the front of its parent.
        # The order of the widgets in a row is their place on the screen.
        import pi_scan.ui.kivy_app

        source = Path(pi_scan.ui.kivy_app.__file__).read_text(encoding="utf-8")
        panes = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "scatter_type"
        ]
        self.assertEqual(len(panes), 1)
        options = {keyword.arg: ast.literal_eval(keyword.value) for keyword in panes[0].keywords}
        self.assertEqual(
            options, {"do_rotation": False, "do_scale": False, "do_translation": False}
        )

    def test_the_window_has_every_screen(self) -> None:
        # Kivy refuses to show a screen that was not added, and the window would close.
        import pi_scan.ui.kivy_app

        source = Path(pi_scan.ui.kivy_app.__file__).read_text(encoding="utf-8")
        calls = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        ]
        named = {
            argument.attr
            for call in calls
            if call.func.attr in {"_make_screen", "_page_row"}
            for argument in call.args[:1]
            if isinstance(argument, ast.Attribute)
        }
        self.assertEqual(named, set(UiScreen.__members__))

    def test_every_button_follows_what_the_state_allows(self) -> None:
        # A button without an entry in the table would always be available.
        import pi_scan.ui.kivy_app

        source = Path(pi_scan.ui.kivy_app.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)

        def command_of(node) -> str | None:
            named = isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            return node.attr if named and node.value.id == "ApplicationCommand" else None

        table = next(
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "controls"
        )
        allowed = {
            command_of(command): permission.attr
            for command, permission in zip(table.keys, table.values, strict=True)
        }
        buttons = {
            command_of(node.elts[1])
            for node in ast.walk(tree)
            if isinstance(node, ast.Tuple) and len(node.elts) == 2
        } - {None}
        self.assertIn("KEEP_FOCUS", buttons)
        self.assertEqual(set(allowed), buttons)
        for command, permission in allowed.items():
            self.assertEqual(permission, _PERMISSIONS[ApplicationCommand[command]])

    def test_a_place_without_a_picture_stays_empty(self) -> None:
        """Kivy draws an image without a picture as a white area."""
        import pi_scan.ui.kivy_app

        source = Path(pi_scan.ui.kivy_app.__file__).read_text(encoding="utf-8")
        images = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"Image", "image_type"}
        ]
        self.assertEqual(len(images), 1)
        options = {keyword.arg: ast.literal_eval(keyword.value) for keyword in images[0].keywords}
        self.assertEqual(options["opacity"], 0)

    def test_the_screen_names_each_setting(self) -> None:
        for setting, value, text in (
            ("zoom", "4.5", "Zoom 4.5"),
            ("zoom", "Min Zoom", "Min Zoom"),
            ("zoom", "Max Zoom", "Max Zoom"),
            ("shutter", "1/250", "1/250 s"),
        ):
            with self.subTest(value=value):
                self.assertEqual(setting_text(setting, value), text)

    def test_create_app_reports_missing_optional_dependency(self) -> None:
        original_import = builtins.__import__
        argument_switches = []

        def controlled_import(name, *args, **kwargs):
            if name == "kivy" or name.startswith("kivy."):
                argument_switches.append(os.environ.get("KIVY_NO_ARGS"))
                raise ModuleNotFoundError("No module named 'kivy'", name="kivy")
            return original_import(name, *args, **kwargs)

        with (
            patch.dict(os.environ),
            patch("builtins.__import__", side_effect=controlled_import),
            self.assertRaisesRegex(KivyUnavailableError, "ui.*extra"),
        ):
            os.environ.pop("KIVY_NO_ARGS", None)
            create_app(Path("unused"))
        # Kivy parses the command line on import, unless this switch is set by then.
        self.assertEqual(argument_switches, ["1"])

    def test_hardware_command_line_switches_are_explicit(self) -> None:
        arguments = build_parser().parse_args(
            [
                "--hardware",
                "--no-gphoto",
                "--no-gpio",
                "--storage-timeout",
                "30",
                "--minimum-free-mib",
                "512",
            ]
        )
        self.assertTrue(arguments.hardware)
        self.assertTrue(arguments.no_gphoto)
        self.assertTrue(arguments.no_gpio)
        self.assertEqual(arguments.storage_timeout, 30)
        self.assertEqual(arguments.minimum_free_mib, 512)

    def test_negative_free_space_reserve_is_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["--minimum-free-mib", "-1"])

    def test_invalid_storage_timeouts_are_rejected_before_ui_startup(self) -> None:
        for timeout in ("-1", "nan", "inf", "-inf"):
            with self.subTest(timeout=timeout), self.assertRaises(SystemExit):
                build_parser().parse_args(["--storage-timeout", timeout])

    def test_zero_storage_timeout_is_valid_for_single_poll_startup(self) -> None:
        arguments = build_parser().parse_args(["--storage-timeout", "0"])
        self.assertEqual(arguments.storage_timeout, 0.0)
