from dataclasses import replace
from unittest import TestCase

from pi_scan.commands import ApplicationCommand, CommandInProgress
from pi_scan.input import InputController, key_name
from pi_scan.viewmodel import PageGeometry, Picture, PreviewViewport, ScannerViewState, UiScreen

# A page of ten times the size of its place.
PAGE = PageGeometry((1000, 1000), (100, 100))
SCANNED = ScannerViewState(
    screen=UiScreen.CAPTURE, even_preview=Picture("0.jpg", 1), odd_preview=Picture("1.jpg", 2)
)
TESTED = ScannerViewState(screen=UiScreen.PREPARATION, odd_test_preview=Picture("test.jpg", 1))


class FakeViewModel:
    def __init__(self, state: ScannerViewState) -> None:
        self.state = state
        self.commands = []
        self.steps = []

    def dispatch(self, command):
        self.commands.append(command)

    def step_setting(self, side, setting, step):
        self.steps.append((side, setting, step))
        return True

    def zoom_preview(self, factor):
        self.state = replace(self.state, viewport=self.state.viewport.zoomed(factor, PAGE))

    def pan_preview(self, x, y):
        self.state = replace(
            self.state, viewport=self.state.viewport.moved(-x * 100, -y * 100, PAGE)
        )

    def reset_preview(self):
        self.state = replace(self.state, viewport=PreviewViewport())

    def close(self):
        self.state = replace(self.state, closing=True)


class InputControllerTests(TestCase):
    def test_capture_keys_only_fire_when_capture_is_enabled(self) -> None:
        controller = InputController()
        disabled = FakeViewModel(ScannerViewState())
        self.assertFalse(controller.handle_key("space", disabled))
        enabled = FakeViewModel(ScannerViewState(can_capture=True))
        self.assertTrue(controller.handle_key("b", enabled))
        self.assertEqual(enabled.commands, [ApplicationCommand.CAPTURE])

    def test_enter_selects_current_workflow_default(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(ScannerViewState(can_focus=True))
        self.assertTrue(controller.handle_key("enter", view_model))
        self.assertEqual(view_model.commands, [ApplicationCommand.FOCUS])

    def test_workflow_hotkeys_dispatch_only_their_enabled_command(self) -> None:
        cases = (
            ("r", "can_rescan", ApplicationCommand.RESCAN),
            ("f", "can_focus", ApplicationCommand.FOCUS),
            ("x", "can_recover", ApplicationCommand.RECOVER),
            ("tab", "can_switch_sides", ApplicationCommand.SWITCH_SIDES),
        )
        for key, capability, command in cases:
            with self.subTest(key=key):
                controller = InputController()
                view_model = FakeViewModel(replace(ScannerViewState(), **{capability: True}))
                self.assertTrue(controller.handle_key(key.upper(), view_model))
                self.assertEqual(view_model.commands, [command])

    def test_enter_follows_workflow_priority_and_supports_numpad(self) -> None:
        cases = (
            ("can_prepare", ApplicationCommand.PREPARE),
            ("can_keep_focus", ApplicationCommand.KEEP_FOCUS),
            ("can_focus", ApplicationCommand.FOCUS),
            ("can_capture", ApplicationCommand.CAPTURE),
            ("can_recover", ApplicationCommand.RECOVER),
        )
        for capability, command in cases:
            with self.subTest(capability=capability):
                view_model = FakeViewModel(replace(ScannerViewState(), **{capability: True}))
                self.assertTrue(InputController().handle_key("numpadenter", view_model))
                self.assertEqual(view_model.commands, [command])
        all_enabled = FakeViewModel(
            ScannerViewState(
                can_prepare=True,
                can_focus=True,
                can_capture=True,
                can_recover=True,
            )
        )
        self.assertTrue(InputController().handle_key("enter", all_enabled))
        self.assertEqual(all_enabled.commands, [ApplicationCommand.PREPARE])

    def test_enter_begins_a_new_book_and_3_continues_the_last(self) -> None:
        for screen in (UiScreen.COMPLETE, UiScreen.START_FAILED):
            state = ScannerViewState(screen=screen, can_initialize=True, can_continue_book=True)
            for key, command in (
                ("enter", ApplicationCommand.INITIALIZE),
                ("1", ApplicationCommand.INITIALIZE),
                ("3", ApplicationCommand.CONTINUE_BOOK),
            ):
                with self.subTest(screen=screen, key=key):
                    view_model = FakeViewModel(state)
                    self.assertTrue(InputController().handle_key(key, view_model))
                    self.assertEqual(view_model.commands, [command])

    def test_enter_keeps_a_focus_that_is_there_and_f_focuses_again(self) -> None:
        state = ScannerViewState(
            screen=UiScreen.FOCUS_CHOICE, can_keep_focus=True, can_focus=True, can_switch_sides=True
        )
        for key, command in (
            ("enter", ApplicationCommand.KEEP_FOCUS),
            ("f", ApplicationCommand.FOCUS),
            ("tab", ApplicationCommand.SWITCH_SIDES),
        ):
            with self.subTest(key=key):
                view_model = FakeViewModel(state)
                self.assertTrue(InputController().handle_key(key, view_model))
                self.assertEqual(view_model.commands, [command])

    def test_letters_choose_the_settings_of_each_camera(self) -> None:
        """U, I, O and P are those of 1.5, where a second screen used them for the shutter."""
        for keys, side, setting in (
            ("ui", "even", "zoom"),
            ("op", "odd", "zoom"),
            ("hj", "even", "shutter"),
            ("kl", "odd", "shutter"),
        ):
            with self.subTest(keys=keys):
                view_model = FakeViewModel(
                    ScannerViewState(screen=UiScreen.PREPARATION, can_prepare=True)
                )
                for key in (*keys, keys[0].upper()):
                    self.assertTrue(InputController().handle_key(key, view_model))
                self.assertEqual(view_model.steps, [(side, setting, step) for step in (-1, 1, -1)])
                self.assertEqual(view_model.commands, [])

    def test_letters_choose_settings_on_no_other_screen(self) -> None:
        for screen in set(UiScreen) - {UiScreen.PREPARATION}:
            view_model = FakeViewModel(ScannerViewState(screen=screen, can_prepare=True))
            for key in "uiophjkl":
                with self.subTest(screen=screen, key=key):
                    self.assertFalse(InputController().handle_key(key, view_model))
            self.assertEqual((view_model.steps, view_model.commands), ([], []))

    def test_pictures_are_enlarged_and_moved_only_where_they_are_shown(self) -> None:
        keys = ("+", "=", "-", "0", "left", "d", "8", "2")
        for screen in UiScreen:
            for pictures in (
                {},
                {"even_test_preview": Picture("test.jpg", 1)},
                {"odd_preview": Picture("1.jpg", 1)},
            ):
                shown = (screen, *pictures) in (
                    (UiScreen.PREPARATION, "even_test_preview"),
                    (UiScreen.CAPTURE, "odd_preview"),
                )
                for key in keys:
                    with self.subTest(screen=screen, pictures=pictures, key=key):
                        start = PreviewViewport(4.0, 0.5, 0.5)
                        view_model = FakeViewModel(
                            ScannerViewState(screen=screen, viewport=start, **pictures)
                        )
                        handled = InputController().handle_key(key, view_model)
                        self.assertEqual(handled, shown)
                        self.assertEqual(view_model.state.viewport != start, shown)

    def test_a_digit_moves_an_enlarged_picture_before_anything_else(self) -> None:
        offered = replace(TESTED, can_apply_update=True)
        for scale, commands, offset in (
            (1.0, [ApplicationCommand.APPLY_UPDATE], 0.0),
            (4.0, [], -0.125),
        ):
            with self.subTest(scale=scale):
                view_model = FakeViewModel(replace(offered, viewport=PreviewViewport(scale)))
                self.assertTrue(InputController().handle_key("2", view_model))
                self.assertEqual(view_model.commands, commands)
                self.assertAlmostEqual(view_model.state.viewport.offset_y, offset)
        # The other digits of the screen keep their meaning.
        view_model = FakeViewModel(
            replace(offered, viewport=PreviewViewport(4.0), can_test_cameras=True)
        )
        self.assertTrue(InputController().handle_key("3", view_model))
        self.assertEqual(view_model.commands, [ApplicationCommand.TEST_CAMERAS])

    def test_a_whole_page_does_not_move(self) -> None:
        view_model = FakeViewModel(SCANNED)
        for key in ("left", "right", "w", "s", "8", "2"):
            with self.subTest(key=key):
                self.assertFalse(InputController().handle_key(key, view_model))
        self.assertEqual(view_model.state.viewport, PreviewViewport())

    def test_the_page_grows_and_shrinks_step_by_step(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(SCANNED)
        for key, scale in (("+", 1.25), ("+", 1.5625), ("-", 1.25), ("-", 1.0), ("-", 1.0)):
            self.assertTrue(controller.handle_key(key, view_model))
            self.assertAlmostEqual(view_model.state.viewport.scale, scale)

    def test_keyboard_zoom_pan_and_reset_are_bounded(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(SCANNED)
        for _ in range(20):
            controller.handle_key("+", view_model)
            controller.handle_key("right", view_model)
        # Two pixels of the screen for each pixel of the page, and its edge at that of the place.
        self.assertEqual(view_model.state.viewport.scale, 20.0)
        self.assertAlmostEqual(view_model.state.viewport.offset_x, 0.95)
        controller.handle_key("0", view_model)
        self.assertEqual(view_model.state.viewport, PreviewViewport())

    def test_keyboard_zoom_out_and_all_pan_aliases(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(replace(SCANNED, viewport=PreviewViewport(scale=4.0)))
        for key in ("left", "a", "up", "w", "down", "s", "-", "-"):
            self.assertTrue(controller.handle_key(key, view_model))
        self.assertAlmostEqual(view_model.state.viewport.scale, 2.56)
        self.assertAlmostEqual(view_model.state.viewport.offset_x, -0.25)
        self.assertAlmostEqual(view_model.state.viewport.offset_y, 0.0)

    def test_unknown_busy_and_dispatch_race_keys_are_not_consumed(self) -> None:
        class RacingViewModel(FakeViewModel):
            def dispatch(self, command):
                raise CommandInProgress("capture already started")

        controller = InputController()
        self.assertFalse(controller.handle_key("?", FakeViewModel(ScannerViewState())))
        self.assertFalse(controller.handle_key("enter", FakeViewModel(ScannerViewState())))
        self.assertFalse(
            controller.handle_key(
                "b",
                FakeViewModel(ScannerViewState(can_capture=True, busy=True)),
            )
        )
        self.assertFalse(
            controller.handle_key(
                "b",
                RacingViewModel(ScannerViewState(can_capture=True)),
            )
        )

    def test_active_low_pedal_triggers_once_per_press(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(ScannerViewState(can_capture=True))
        self.assertFalse(controller.handle_pedal_level(1, view_model))
        self.assertTrue(controller.handle_pedal_level(0, view_model))
        self.assertFalse(controller.handle_pedal_level(0, view_model))
        self.assertEqual(view_model.commands, [ApplicationCommand.CAPTURE])
        controller.handle_pedal_level(1, view_model)
        self.assertTrue(controller.handle_pedal_level(0, view_model))
        self.assertEqual(len(view_model.commands), 2)

    def test_pedal_is_ignored_while_busy(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(ScannerViewState(can_capture=True, busy=True))
        controller.handle_pedal_level(1, view_model)
        self.assertFalse(controller.handle_pedal_level(0, view_model))
        self.assertEqual(view_model.commands, [])

    def test_pedal_is_ignored_when_capture_disabled_or_dispatch_races(self) -> None:
        class RacingViewModel(FakeViewModel):
            def dispatch(self, command):
                raise CommandInProgress("capture already started")

        for view_model in (
            FakeViewModel(ScannerViewState(can_capture=False)),
            RacingViewModel(ScannerViewState(can_capture=True)),
        ):
            with self.subTest(view_model=type(view_model).__name__):
                controller = InputController()
                self.assertFalse(controller.handle_pedal_level(1, view_model))
                self.assertFalse(controller.handle_pedal_level(0, view_model))

    def test_invalid_pedal_level_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            InputController().handle_pedal_level(2, FakeViewModel(ScannerViewState()))

    def test_enter_and_one_repeat_a_failed_start_and_begin_the_next_book(self) -> None:
        failed = ScannerViewState(screen=UiScreen.START_FAILED, can_initialize=True)
        finished = ScannerViewState(screen=UiScreen.COMPLETE, can_initialize=True)
        exchanged = ScannerViewState(screen=UiScreen.STORAGE_EXCHANGED, can_initialize=True)
        for state in (failed, finished, exchanged):
            for key in ("enter", "numpadenter", "1"):
                with self.subTest(screen=state.screen, key=key):
                    view_model = FakeViewModel(state)
                    self.assertTrue(InputController().handle_key(key, view_model))
                    self.assertEqual(view_model.commands, [ApplicationCommand.INITIALIZE])
        for state in (replace(failed, busy=True), ScannerViewState()):
            with self.subTest(state=state):
                view_model = FakeViewModel(state)
                self.assertFalse(InputController().handle_key("enter", view_model))
                self.assertEqual(view_model.commands, [])


class WindowKeyTests(TestCase):
    """Keys as Kivy 2.3 reports them: a number and, for some, a character."""

    def test_keys_without_a_usable_character_are_named_by_their_number(self) -> None:
        for number, character, name in (
            (9, None, "tab"),
            (9, "\t", "tab"),
            (13, None, "enter"),
            (13, "\r", "enter"),
            (271, None, "numpadenter"),
            (273, None, "up"),
            (274, None, "down"),
            (275, None, "right"),
            (276, None, "left"),
            (256, chr(256), "0"),
            (257, chr(257), "1"),
            (265, chr(265), "9"),
            (269, chr(269), "-"),
            (270, chr(270), "+"),
        ):
            with self.subTest(number=number, character=character):
                self.assertEqual(key_name(number, character), name)

    def test_other_keys_are_named_by_their_character(self) -> None:
        self.assertEqual(key_name(98, "b"), "b")
        self.assertEqual(key_name(49, "1"), "1")
        self.assertEqual(key_name(32, " "), " ")
        self.assertEqual(key_name(304, None), "")

    def test_enter_tab_and_the_numeric_keypad_operate_the_scanner(self) -> None:
        for number, character, state, command in (
            (13, "\r", {"can_focus": True}, ApplicationCommand.FOCUS),
            (271, None, {"can_capture": True}, ApplicationCommand.CAPTURE),
            (9, "\t", {"can_switch_sides": True}, ApplicationCommand.SWITCH_SIDES),
            (
                257,
                chr(257),
                {"screen": UiScreen.PREPARATION, "can_prepare": True},
                ApplicationCommand.PREPARE,
            ),
            (
                261,
                chr(261),
                {"screen": UiScreen.CAPTURE, "can_finish": True},
                ApplicationCommand.FINISH,
            ),
        ):
            with self.subTest(number=number):
                view_model = FakeViewModel(replace(ScannerViewState(), **state))
                self.assertTrue(InputController().press_key(number, character, view_model))
                self.assertEqual(view_model.commands, [command])

    def test_a_held_key_runs_its_command_once(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(ScannerViewState(can_capture=True))
        self.assertTrue(controller.press_key(98, "b", view_model))
        self.assertFalse(controller.press_key(98, "b", view_model))
        self.assertEqual(view_model.commands, [ApplicationCommand.CAPTURE])
        controller.release_key(98)
        self.assertTrue(controller.press_key(98, "b", view_model))
        self.assertEqual(len(view_model.commands), 2)

    def test_a_key_held_while_the_scanner_is_busy_does_not_act_afterwards(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(ScannerViewState(can_capture=True, busy=True))
        self.assertFalse(controller.press_key(13, "\r", view_model))
        view_model.state = ScannerViewState(can_capture=True)
        self.assertFalse(controller.press_key(13, "\r", view_model))
        self.assertEqual(view_model.commands, [])

    def test_a_held_key_chooses_one_other_value(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(ScannerViewState(screen=UiScreen.PREPARATION))
        self.assertTrue(controller.press_key(105, "i", view_model))
        self.assertFalse(controller.press_key(105, "i", view_model))
        controller.release_key(105)
        self.assertTrue(controller.press_key(105, "i", view_model))
        self.assertEqual(view_model.steps, [("even", "zoom", 1)] * 2)

    def test_the_preview_follows_a_held_key(self) -> None:
        controller = InputController()
        view_model = FakeViewModel(replace(SCANNED, viewport=PreviewViewport(4.0)))
        for _ in range(3):
            self.assertTrue(controller.press_key(275, None, view_model))
        self.assertAlmostEqual(view_model.state.viewport.offset_x, 0.375)
