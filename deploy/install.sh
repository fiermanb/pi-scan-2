#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "install.sh must be run as root" >&2
    exit 2
fi

pi_scan_user="${1:-${SUDO_USER:-pi}}"
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
install_root=/opt/pi-scan

case "$pi_scan_user" in
    ""|*[!A-Za-z0-9_.-]*)
        echo "invalid appliance user name: $pi_scan_user" >&2
        exit 2
        ;;
esac

# Pi Scan runs unprivileged in the desktop session of this account, so root is never
# the right answer.
if [ "$pi_scan_user" = "root" ]; then
    echo "the appliance must not run as root" >&2
    echo "pass the account that runs the desktop, as in: sh deploy/install.sh pi" >&2
    exit 2
fi

for required_command in python3.13 chdkptp lsblk udisksctl; do
    if ! command -v "$required_command" >/dev/null 2>&1; then
        echo "$required_command is required" >&2
        exit 2
    fi
done
if ! ldconfig -p | grep -q 'libturbojpeg\.so\.0'; then
    echo "libturbojpeg0 is required to store the pages upright" >&2
    echo "install it with: sudo apt install -y libturbojpeg0" >&2
    exit 2
fi
if ! id "$pi_scan_user" >/dev/null 2>&1; then
    echo "unknown appliance user: $pi_scan_user" >&2
    echo "Raspberry Pi OS has created no default 'pi' account since April 2022." >&2
    echo "Pass the account that runs the desktop session." >&2
    exit 2
fi

getent group pi-scan >/dev/null 2>&1 || groupadd --system pi-scan
usermod -a -G pi-scan,gpio,plugdev "$pi_scan_user"

install -d -m 0755 "$install_root"
python3.13 -m venv "$install_root/venv"
"$install_root/venv/bin/python" -m pip install --upgrade pip
"$install_root/venv/bin/python" -m pip install --upgrade "${repo_root}[ui,hardware]"
# Reinstall the application itself even when its version has not changed, so
# re-running the installer with a rebuilt tree actually replaces the code.
"$install_root/venv/bin/python" -m pip install --force-reinstall --no-deps "$repo_root"
# Pi Scan itself installs an update that the scan disk carries.
chown -R "$pi_scan_user" "$install_root/venv"

# The settings of a console outlive a new installation.
if [ -e /etc/default/pi-scan ]; then
    echo "Kept the settings in /etc/default/pi-scan."
else
    install -m 0644 "$repo_root/deploy/pi-scan.env" /etc/default/pi-scan
fi
install -m 0644 "$repo_root/deploy/99-pi-scan.rules" \
    /etc/udev/rules.d/99-pi-scan.rules
udevadm control --reload-rules

# A service of this name would start a second Pi Scan beside the one of the desktop.
if [ -e /etc/systemd/system/pi-scan.service ]; then
    systemctl disable --now pi-scan.service
    rm -f /etc/systemd/system/pi-scan.service
    systemctl daemon-reload
fi

# Pi Scan starts from the desktop session, because UDisks lets only a session mount and
# eject the scan disk without an administrator password. Both files belong to the
# account, as only this account has access to the cameras.
account_home=$(getent passwd "$pi_scan_user" | cut -d: -f6)
desktop_entry="$account_home/.local/share/applications/pi-scan.desktop"
autostart_entry="$account_home/.config/autostart/pi-scan.desktop"
as_user() {
    runuser -u "$pi_scan_user" -- "$@"
}
as_user mkdir -p "$(dirname "$desktop_entry")" "$(dirname "$autostart_entry")"
as_user tee "$desktop_entry" < "$repo_root/deploy/pi-scan.desktop" >/dev/null
as_user ln -sfn "$desktop_entry" "$autostart_entry"

echo "Installed Pi Scan for user $pi_scan_user."
echo "It starts when $pi_scan_user logs in to the desktop, or from the menu: Graphics > Pi Scan."
echo "The settings are in /etc/default/pi-scan."
echo "Restart the computer now: sudo reboot"
