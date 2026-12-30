from unittest import TestCase

from pi_scan.cameras.chdk.discovery import parse_device_list
from pi_scan.cameras.chdk.errors import ChdkDiscoveryParseError

DEVICE_LIST = r"""
___> list
1:Canon PowerShot D10 b=bus-0 d=\\.\libusb0-0001 v=0x4a9 p=0x31bc s=12345678
*2:Canon PowerShot A540 b=bus-0 d=\\.\libusb0-0002 v=0x4a9 p=0x311b s=87654321
"""


class ChdkDiscoveryTests(TestCase):
    def test_parses_documented_device_list_format(self) -> None:
        devices = parse_device_list(DEVICE_LIST)

        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].model, "Canon PowerShot D10")
        self.assertEqual(devices[0].serial_number, "12345678")
        self.assertEqual(devices[0].identity.identifier, "12345678")
        self.assertEqual(devices[1].status, "*")
        self.assertEqual(devices[1].serial_number, "87654321")
        self.assertEqual(devices[1].identity.identifier, "87654321")
        self.assertEqual(devices[1].identity.backend, "chdk")

    def test_rejects_camera_without_a_serial_number(self) -> None:
        """Pi Scan 1.5 keyed pi-scan.conf by serial; a port-derived key would move."""
        output = r"1:Canon PowerShot A540 b=bus-0 d=device-1 v=0x4a9 p=0x311b s=nil"
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "reports no serial number"):
            parse_device_list(output)

    def test_connection_selector_escapes_lua_pattern_characters(self) -> None:
        device = parse_device_list(DEVICE_LIST)[0]
        self.assertEqual(
            device.connection.cli_spec(),
            r"-b=bus%-0 -d=\\%.\libusb0%-0001",
        )

    def test_rejects_reported_usb_query_error(self) -> None:
        output = "!1 b=bus-0 d=device-1 ERROR: failed to get device status"
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "failed to get device status"):
            parse_device_list(output)

    def test_rejects_unknown_output_instead_of_silently_losing_camera(self) -> None:
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "unexpected output"):
            parse_device_list("a format introduced by an incompatible chdkptp version")

    def test_rejects_duplicate_device_index(self) -> None:
        output = (
            "1:Canon One b=bus-0 d=device-1 v=0x4a9 p=0x1 s=one\n"
            "1:Canon Two b=bus-0 d=device-2 v=0x4a9 p=0x2 s=two"
        )
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "duplicate CHDK device index: 1"):
            parse_device_list(output)

    def test_rejects_duplicate_usb_connection(self) -> None:
        output = (
            "1:Canon One b=bus-0 d=device-1 v=0x4a9 p=0x1 s=one\n"
            "2:Canon Two b=bus-0 d=device-1 v=0x4a9 p=0x2 s=two"
        )
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "duplicate CHDK USB connection"):
            parse_device_list(output)

    def test_rejects_empty_camera_model(self) -> None:
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "model cannot be empty"):
            parse_device_list("1: b=bus-0 d=device-1 v=0x4a9 p=0x3259 s=serial")

    def test_rejects_invalid_usb_identifier(self) -> None:
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "invalid CHDK USB"):
            parse_device_list("1:Canon A2500 b=bus-0 d=device-1 v=not-a-vendor p=0x3259 s=serial")

    def test_appliance_mode_keeps_valid_devices_and_reports_bad_usb_entry(self) -> None:
        warnings = []
        devices = parse_device_list(
            DEVICE_LIST + "\n!3 b=bus-0 d=device-3 ERROR: failed to get device status",
            warning_sink=warnings.append,
        )
        self.assertEqual(len(devices), 2)
        self.assertEqual(
            warnings,
            [
                "bus-0/device-3: failed to get device status",
            ],
        )

    def test_appliance_mode_still_rejects_unknown_enumeration_format(self) -> None:
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "unexpected output"):
            parse_device_list(
                DEVICE_LIST + "\nan unrelated diagnostic line",
                warning_sink=lambda warning: None,
            )

    def test_passes_over_the_steps_of_opening_a_camera(self) -> None:
        """chdkptp r1528 reports a first attempt that failed and then opens the camera."""
        warnings = []
        devices = parse_device_list(
            "open_camera_dev_usb: ptp_opensession failed 0x2019\n"
            "Device status 0x2019\n"
            "open_camera_dev_usb: ptp_opensession failed 0x2ff\n"
            "Device status OK\n"
            "-1:Canon PowerShot A2500 b=001 d=005 v=0x4a9 p=0x3271 s=11111111\n"
            "-2:Canon PowerShot A2500 b=001 d=006 v=0x4a9 p=0x3271 s=22222222\n",
            warning_sink=warnings.append,
        )
        self.assertEqual([device.serial_number for device in devices], ["11111111", "22222222"])
        self.assertEqual(warnings, [])

    def test_reports_a_camera_that_could_not_be_opened(self) -> None:
        output = (
            "open_camera_dev_usb: ptp_opensession failed 0x2ff\n"
            "Device status OK\n"
            "open_camera_dev_usb: ptp_opensession 2 failed: 0x2ff\n"
            "open_camera_dev_usb: init_ptp_usb 1 failed\n"
            "Could not get device info!\n"
            "-1:Canon PowerShot A2500 b=001 d=005 v=0x4a9 p=0x3271 s=11111111\n"
            "!2: b=001 d=006 ERROR: connection failed\n"
        )
        warnings = []
        devices = parse_device_list(output, warning_sink=warnings.append)
        self.assertEqual([device.serial_number for device in devices], ["11111111"])
        self.assertEqual(warnings, ["001/006: connection failed"])
        with self.assertRaisesRegex(ChdkDiscoveryParseError, "001/006: connection failed"):
            parse_device_list(output)
