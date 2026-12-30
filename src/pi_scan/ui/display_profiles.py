"""Display-server configuration for the Kivy window.

Kivy reaches the screen through SDL2, which picks its backend from the
environment. The appliance therefore needs the right variables set before the
window is created, and which ones are right depends on the session the scanner
account is running, not on the model of Raspberry Pi.

Two profiles cover every board. `x11` opens an X11 window. It serves an X11
desktop, and through Xwayland also a Wayland desktop such as labwc on current
Raspberry Pi OS. `wayland` asks SDL for a Wayland window first and for an X11
window second. The SDL2 library inside the Kivy 2.3 package for 64-bit ARM has no
Wayland support. Without the second name Kivy would then leave SDL2 and open a
window that does not fill the screen.

Most of these variables come from the session and cannot be invented here: a
compositor names its socket, and the runtime directory belongs to the login
session. What this can do is fill in the conventional default where one exists,
set the SDL backend so it does not guess, and say plainly which variable is
missing instead of leaving Kivy to fail somewhere further down.
"""

from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass


class DisplayUnavailable(RuntimeError):
    """The environment does not describe a usable display for this profile."""


@dataclass(frozen=True, slots=True)
class DisplayProfile:
    name: str
    description: str
    session_type: str
    defaults: dict[str, str]
    overrides: dict[str, str]
    required: tuple[str, ...]


X11 = DisplayProfile(
    name="x11",
    description="X11 window, in an X11 or a Wayland desktop session",
    session_type="x11",
    defaults={"DISPLAY": ":0"},
    overrides={"SDL_VIDEODRIVER": "x11"},
    required=("DISPLAY",),
)

WAYLAND = DisplayProfile(
    name="wayland",
    description="Wayland session such as labwc on current Raspberry Pi OS",
    session_type="wayland",
    defaults={"WAYLAND_DISPLAY": "wayland-0"},
    overrides={"SDL_VIDEODRIVER": "wayland,x11"},
    # The runtime directory belongs to the login session; guessing it would
    # point SDL at a socket the account may not own.
    required=("WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"),
)

PROFILES: dict[str, DisplayProfile] = {profile.name: profile for profile in (X11, WAYLAND)}
DEFAULT_PROFILE = X11.name
AUTOMATIC = "auto"


def detect_profile(environment: Mapping[str, str]) -> DisplayProfile:
    """Choose a profile from the session type the desktop advertises."""
    session_type = environment.get("XDG_SESSION_TYPE", "").strip().lower()
    for profile in PROFILES.values():
        if profile.session_type == session_type:
            return profile
    return PROFILES[DEFAULT_PROFILE]


def select_display_profile(name: str | None, environment: Mapping[str, str]) -> DisplayProfile:
    if name is None or name == AUTOMATIC:
        return detect_profile(environment)
    try:
        return PROFILES[name]
    except KeyError:
        known = ", ".join([*sorted(PROFILES), AUTOMATIC])
        raise ValueError(f"unknown display profile {name!r}; expected one of {known}") from None


def apply_display_profile(profile: DisplayProfile, environment: MutableMapping[str, str]) -> None:
    """Complete and validate the display environment. Run before Kivy starts."""
    for variable, value in profile.defaults.items():
        if not environment.get(variable):
            environment[variable] = value
    environment.update(profile.overrides)
    missing = [variable for variable in profile.required if not environment.get(variable)]
    if missing:
        raise DisplayUnavailable(
            f"the {profile.name} display profile needs {', '.join(missing)}; "
            "set it in /etc/default/pi-scan or choose another profile"
        )
