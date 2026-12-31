import configparser
import shlex
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_linux_and_python_files_are_pinned_to_lf_line_endings():
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert ".gitattributes text eol=lf" in attributes
    assert ".gitignore text eol=lf" in attributes
    for pattern in ("*.py", "*.toml", "*.yml", "*.sh", "*.desktop", "*.rules", "*.env"):
        assert f"{pattern} text eol=lf" in attributes


def test_desktop_entry_runs_hardware_mode_with_the_settings_of_the_console():
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read_string((ROOT / "deploy" / "pi-scan.desktop").read_text(encoding="utf-8"))
    entry = parser["Desktop Entry"]
    assert entry["Type"] == "Application"
    assert entry["Name"] == "Pi Scan"
    assert entry["Terminal"] == "false"
    # A percent sign is a code of the desktop, such as %f for the name of a file.
    assert "%" not in entry["Exec"]
    program, option, script = shlex.split(entry["Exec"])
    assert (program, option) == ("sh", "-c")
    steps = [step.strip() for step in script.split(";")]
    # The first step exports the settings, so that they reach the program.
    assert steps[:2] == ["set -a", ". /etc/default/pi-scan"]
    assert "KCFG_GRAPHICS_FULLSCREEN=auto" in steps
    assert steps[-1] == "exec /opt/pi-scan/venv/bin/pi-scan-ui --hardware"


def test_settings_file_holds_assignments_for_the_shell():
    """The desktop entry reads the file with the shell, and the session knows the display."""
    environment = (ROOT / "deploy" / "pi-scan.env").read_text(encoding="utf-8")
    settings = [line for line in environment.splitlines() if line and not line.startswith("#")]
    assert settings == [
        "PI_SCAN_DISPLAY=x11",
        "PI_SCAN_INPUT=mouse",
        "PI_SCAN_WHITE_BALANCE=auto",
        "PI_SCAN_CAMERA_ERRORS=show",
        "PI_SCAN_PEDAL=on",
    ]


def test_deployment_guide_describes_the_display_servers():
    readme = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
    assert "## Display server" in readme
    assert "labwc" in readme
    assert "Raspberry Pi 5" in readme


def test_both_display_profiles_are_reachable_from_the_deployment():
    environment = (ROOT / "deploy" / "pi-scan.env").read_text(encoding="utf-8")
    for profile in ("x11", "wayland", "auto"):
        assert profile in environment, profile


# Any of these says the same thing; pinning one spelling would fail the next
# time a document is rewritten in different words rather than made less honest.
QUALIFICATION_CAVEATS = (
    "untested",
    "deferred",
    "not been qualified",
    "not yet been qualified",
    "remains to be completed",
    "not claimed",
)

# README.md is an overview of how the software is meant to run, not a status
# report, so the deferral is recorded in the deployment and release documents.
DEPLOYMENT_DOCUMENTS = ("MIGRATION.md", "RELEASE_CHECKLIST.md", "deploy/README.md")


def test_no_document_claims_wayland_or_raspberry_pi_5_support():
    for name in DEPLOYMENT_DOCUMENTS:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "Wayland" in text, name
        assert "labwc" in text or "Raspberry Pi 5" in text, name
        assert any(caveat in text for caveat in QUALIFICATION_CAVEATS), name


def test_udev_rules_are_group_scoped_not_world_writable():
    rules = (ROOT / "deploy" / "99-pi-scan.rules").read_text(encoding="utf-8")
    assert 'GROUP="pi-scan"' in rules
    assert 'MODE="0660"' in rules
    assert 'MODE="0666"' not in rules
    assert 'ATTR{idVendor}=="04a9"' in rules
    assert 'ENV{ID_GPHOTO2}=="1"' in rules


def test_installer_checks_its_preconditions_before_it_changes_the_system():
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    checks = (
        'if [ "$(id -u)" -ne 0 ]',
        "*[!A-Za-z0-9_.-]*)",
        'echo "invalid appliance user name:',
        "for required_command in python3.13 chdkptp lsblk udisksctl",
        'command -v "$required_command"',
        'echo "unknown appliance user:',
    )
    for check in checks:
        assert installer.index(check) < installer.index("groupadd"), check
    assert "python3.13 -m venv" in installer
    assert '99-pi-scan.rules" \\\n    /etc/udev/rules.d/99-pi-scan.rules' in installer


def test_installer_starts_pi_scan_from_the_desktop_session():
    """UDisks lets only a program of that session eject the scan disk without a password."""
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert '"$repo_root/deploy/pi-scan.desktop"' in installer
    assert 'desktop_entry="$account_home/.local/share/applications/pi-scan.desktop"' in installer
    assert 'autostart_entry="$account_home/.config/autostart/pi-scan.desktop"' in installer
    # Files that root creates in a home folder would not belong to the account.
    assert 'runuser -u "$pi_scan_user" -- "$@"' in installer
    for step in ("mkdir -p", 'tee "$desktop_entry"', 'ln -sfn "$desktop_entry"'):
        assert f"as_user {step}" in installer


def test_installer_removes_the_service_of_an_earlier_installation():
    """A service would start a second Pi Scan beside the one of the desktop."""
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "systemctl disable --now pi-scan.service" in installer
    assert "rm -f /etc/systemd/system/pi-scan.service" in installer
    assert "systemctl enable" not in installer
    assert not list((ROOT / "deploy").glob("*.service"))


def test_installer_keeps_the_settings_of_the_console():
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    kept = installer.index("if [ -e /etc/default/pi-scan ]; then")
    assert kept < installer.index('"$repo_root/deploy/pi-scan.env" /etc/default/pi-scan')


def test_installer_lets_the_account_install_an_update_from_the_scan_disk():
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    given = installer.index('chown -R "$pi_scan_user" "$install_root/venv"')
    assert given > installer.rindex("-m pip install")


def test_python313_ci_checks_rewrite_without_parsing_legacy_python2():
    workflow = (ROOT / ".github" / "workflows" / "python313.yml").read_text(encoding="utf-8")
    assert 'python-version: "3.13"' in workflow
    assert "ruff check src tests" in workflow
    assert "ruff format --check src tests" in workflow
    assert "run: pyright" in workflow
    assert "sh -n deploy/install.sh" in workflow
    assert "python -W error -m pytest --cov=pi_scan --cov-report=term-missing -q" in workflow
    assert "compileall -q src/pi_scan tests" in workflow
    assert "python -m build" in workflow
    assert "tar -tzf dist/*.tar.gz | grep -q '/deploy/install.sh$'" in workflow
    assert "tar -tzf dist/*.tar.gz | grep -q '/deploy/pi-scan.desktop$'" in workflow
    assert "tar -tzf dist/*.tar.gz | grep -q '/MIGRATION.md$'" in workflow
    assert "pip install --force-reinstall --no-deps dist/*.whl" in workflow
    assert "pi-scan-sim --output wheel-smoke-scans --pairs 1 --dng --quiet" in workflow
    assert "test -s wheel-smoke-scans/0000.jpg" in workflow
    assert "test -s wheel-smoke-scans/0001.dng" in workflow
    assert "pip install --force-reinstall --no-deps dist/*.tar.gz" in workflow
    assert "pi-scan-sim --output sdist-smoke-scans --pairs 1 --dng --quiet" in workflow
    assert "test -s sdist-smoke-scans/0000.jpg" in workflow
    assert "test -s sdist-smoke-scans/0001.dng" in workflow


def test_source_manifest_includes_appliance_deployment_templates():
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "include CAMERAS.md" in manifest
    assert "include CHANGELOG.md" in manifest
    assert "include MIGRATION.md" in manifest
    assert "include RELEASE_CHECKLIST.md" in manifest
    assert "recursive-include deploy *" in manifest


def test_installation_guide_states_the_preconditions_the_installer_enforces():
    guide = (ROOT / "INSTALL.md").read_text(encoding="utf-8")
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    for command in ("python3.13", "chdkptp", "lsblk", "udisksctl"):
        assert command in installer
        assert command in guide
    for path in ("/opt/pi-scan/venv", "/etc/default/pi-scan", "/etc/udev/rules.d/99-pi-scan.rules"):
        assert path in guide


def test_installation_guide_does_not_promise_untested_hardware():
    guide = (ROOT / "INSTALL.md").read_text(encoding="utf-8")
    assert "Wayland" in guide
    assert "Raspberry Pi 5" in guide
    assert "A foot pedal on GPIO and other hardware are untested." in " ".join(guide.split())


def test_installation_guide_ships_with_the_source_distribution():
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "include INSTALL.md" in manifest
    workflow = (ROOT / ".github" / "workflows" / "python313.yml").read_text(encoding="utf-8")
    assert "/INSTALL.md$" in workflow


def test_installer_defaults_to_the_account_that_invoked_sudo():
    """Raspberry Pi OS has created no default 'pi' account since April 2022."""
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert 'pi_scan_user="${1:-${SUDO_USER:-pi}}"' in installer
    assert 'pi_scan_user="${1:-pi}"' not in installer
    assert "no default 'pi' account since April 2022" in installer


def test_installer_refuses_to_run_the_appliance_as_root():
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert '[ "$pi_scan_user" = "root" ]' in installer
    assert "the appliance must not run as root" in installer


def test_installer_replaces_the_application_when_the_version_is_unchanged():
    """A rebuilt test tree must reach the scanner, and its version does not move."""
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert '-m pip install --force-reinstall --no-deps "$repo_root"' in installer


def test_documented_install_command_matches_the_installer_default():
    for name in (ROOT / "INSTALL.md", ROOT / "README.md", ROOT / "deploy" / "README.md"):
        text = name.read_text(encoding="utf-8")
        assert "sudo sh deploy/install.sh" in text
        assert "sudo sh deploy/install.sh pi" not in text
