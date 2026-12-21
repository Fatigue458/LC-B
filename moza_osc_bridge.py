"""Moza wheel + pedals -> VRChat OSC input bridge (Windows, standard library only).

Reads a racing wheelbase and pedals through the Windows joystick API (winmm, via
ctypes) and sends VRChat's standard OSC input messages, so a car in a VRChat
world can be driven with real sim-racing hardware:

    /input/Horizontal  float -1..1   steering (-1 = full left, +1 = full right)
    /input/Vertical    float -1..1   throttle - brake
    /input/Jump        int 1/0       upshift paddle
    /input/UseLeft     int 1/0       downshift paddle (left-hand Use)
    /input/GrabLeft, GrabRight, DropLeft   int 1/0
                                     wheel-button commands, as 3-bit frames (see CommandChannel)
    /input/DropRight   int 1/0       clutch paddle pulled (past halfway)

Wheel inputs are only sent while you sit in a car: the world writes "[LSSEAT] 1" lines into
VRChat's log file while you are seated (and "[LSSEAT] 0" when you get out), and the bridge reads
them. Out of the car nothing is sent, so the wheel cannot walk or turn your avatar
(--no-seat-gate sends all the time, as older versions did).

Optional extras (both read the VRChat log file, where the world writes [LSFFB] lines while
you drive in sim-wheel mode):
  * centre-deadzone compensation: VRChat ignores small /input/Horizontal values; the bridge
    measures how much and pushes small steering values past that deadzone;
  * force feedback on the wheelbase through SDL2 haptics (needs pysdl2 + pysdl2-dll; the
    rest of the bridge only needs the standard library).

Run with no arguments to drive (the first run starts a calibration wizard).
Other modes: --calibrate, --list, --monitor, --test, --probe-deadzone, --ffb-info,
--ffb-test, --selftest (see --help).
"""

import argparse
import atexit
import ctypes
import json
import math
import os
import shutil
import signal
import socket
import struct
import sys
import tempfile
import threading
import time
from collections import deque, namedtuple
from pathlib import Path

try:  # Windows-only helpers; the OSC half of this file still imports elsewhere.
    import msvcrt
    import winreg
except ImportError:
    msvcrt = None
    winreg = None

# ----------------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------------

CONFIG_NAME = "moza_bridge_config.json"
CONFIG_VERSION = 1

OSC_STEER = "/input/Horizontal"
OSC_DRIVE = "/input/Vertical"
OSC_UPSHIFT = "/input/Jump"
OSC_DOWNSHIFT = "/input/UseLeft"   # left hand only: right-hand Use also comes from mouse clicks
OSC_CMD_BITS = ("/input/GrabLeft", "/input/GrabRight", "/input/DropLeft")
OSC_CLUTCH = "/input/DropRight"
ZERO_VALUES = ((OSC_STEER, 0.0), (OSC_DRIVE, 0.0), (OSC_UPSHIFT, 0), (OSC_DOWNSHIFT, 0)) + tuple(
    (address, 0) for address in OSC_CMD_BITS) + ((OSC_CLUTCH, 0),)
CMD_START = 7                # "all three" bits: a command starts
CMD_BASE = 6                 # symbols 1..6: command = (hi - 1) * 6 + lo, up to 36
CLUTCH_ON = 0.5              # a clutch paddle pulled past this counts as clutch in

# Car functions that can be put on wheel buttons: (key, label, world command number, repeats while
# held). The numbers must match CarController.RunCommand in the world.
COMMANDS = (
    ("reset_to_pit", "Reset to pit", 1, False),
    ("exit_car", "Exit car", 2, False),
    # 3 was the gearbox auto / manual switch: the cars are always manual now (2026-12-13)
    ("sim_wheel", "Sim wheel / pad", 4, False),
    ("fit_seat", "Fit seat", 5, False),
    ("seat_up", "Seat up", 6, True),
    ("seat_down", "Seat down", 7, True),
    ("seat_forward", "Seat forward", 8, True),
    ("seat_back", "Seat back", 9, True),
    ("seat_left", "Seat left", 27, True),
    ("seat_right", "Seat right", 28, True),
    ("tc_long_up", "TC long +", 10, True),
    ("tc_long_down", "TC long -", 11, True),
    ("tc_lat_up", "TC lat +", 12, True),
    ("tc_lat_down", "TC lat -", 13, True),
    ("tc_power_up", "TC power +", 14, True),
    ("tc_power_down", "TC power -", 15, True),
    ("arb_front_up", "Front ARB +", 16, True),
    ("arb_front_down", "Front ARB -", 17, True),
    ("arb_rear_up", "Rear ARB +", 18, True),
    ("arb_rear_down", "Rear ARB -", 19, True),
    ("bias_up", "Brake bias + (front)", 20, True),
    ("bias_down", "Brake bias - (rear)", 21, True),
    ("migration_up", "Brake migration +", 29, True),     # world 2026-12-20: more bias moves rearward as the pedal is let off
    ("migration_down", "Brake migration -", 30, True),
    ("abs", "ABS on / off", 22, False),
    ("abs_up", "ABS +", 25, True),              # safety car: 12 positions; the other cars: on
    ("abs_down", "ABS -", 26, True),            # towards off
    ("flash", "Flash headlights", 23, False),
    ("pit_limiter", "Pit limiter on / off", 24, False),
)
COMMAND_KEYS = tuple(c[0] for c in COMMANDS)
COMMAND_BY_KEY = {c[0]: c for c in COMMANDS}
CMD_FRAME_S = 0.06           # each 4-bit frame is held this long (several VRChat frames)
CMD_REPEAT_DELAY_S = 0.5     # +/- buttons: first repeat after this long held
CMD_REPEAT_S = 0.4           # then one step per this (one command takes 6 frames = 0.36 s)
CMD_QUEUE_MAX = 4

DEFAULT_SETTINGS = {
    "host": "127.0.0.1",
    "port": 9000,
    "rate_hz": 120,
    "keepalive_s": 0.25,
    "steering_range_fraction": 0.5,
    "steering_deadzone": 0.0,
    "steering_gamma": 1.0,
    "throttle_deadzone": 0.02,
    "brake_deadzone": 0.02,
    "brake_gamma": 1.0,
    "invert_steering": False,
    "invert_throttle": False,
    "invert_brake": False,
    "shift_min_pulse_ms": 60,
    "osc_deadzone_compensation": 0.0,
    "osc_deadzone_radial": False,
    "auto_deadzone": True,
    "vrchat_log_dir": "",
    "seat_gate": True,
    "auto_update": True,
    "ffb_enabled": True,
    "ffb_gain": 0.5,
    "ffb_rumble_gain": 0.3,
    "ffb_invert": False,
    "ffb_max": 0.8,
    "ffb_rumble_hz": 30.0,
    "ffb_engine_gain": 0.2,
    "ffb_engine_hz": 60.0,
    "ffb_lock_gain": 0.35,
    "ffb_shift_gain": 0.35,
    "ffb_smoothing_ms": 20.0,
    "ffb_min_force": 0.0,
    "ffb_tyre_weight": 0.5,
    "ffb_road_grain": 0.5,
    "ffb_wheel_degrees": 900.0,
    "ffb_window": True,
    "ffb_device_name": "",
}
SETTING_LIMITS = {
    "port": (1, 65535),
    "rate_hz": (10, 1000),
    "keepalive_s": (0.05, 5.0),
    "steering_range_fraction": (0.05, 1.0),
    "steering_deadzone": (0.0, 0.9),
    "steering_gamma": (0.1, 10.0),
    "throttle_deadzone": (0.0, 0.9),
    "brake_deadzone": (0.0, 0.9),
    "brake_gamma": (0.1, 10.0),
    "shift_min_pulse_ms": (0, 1000),
    "osc_deadzone_compensation": (0.0, 0.5),
    "ffb_gain": (0.0, 1.0),
    "ffb_rumble_gain": (0.0, 1.0),
    "ffb_max": (0.0, 1.0),
    "ffb_rumble_hz": (5.0, 100.0),
    "ffb_engine_gain": (0.0, 1.0),
    "ffb_engine_hz": (15.0, 120.0),
    "ffb_lock_gain": (0.0, 1.0),
    "ffb_shift_gain": (0.0, 1.0),
    "ffb_smoothing_ms": (0.0, 150.0),
    "ffb_min_force": (0.0, 0.3),
    "ffb_tyre_weight": (0.0, 1.0),
    "ffb_road_grain": (0.0, 1.0),
    "ffb_wheel_degrees": (180.0, 2880.0),
}
CLI_SETTINGS = (  # (flag, setting, type, help)
    ("--host", "host", str, "OSC target host (default 127.0.0.1)"),
    ("--port", "port", int, "OSC target UDP port (default 9000, VRChat's OSC-in port)"),
    ("--rate", "rate_hz", int, "controller polling rate in Hz (default 120)"),
    ("--steering-range", "steering_range_fraction", float,
     "fraction of the wheel's travel that gives full lock (default 0.5)"),
    ("--steering-deadzone", "steering_deadzone", float, "steering deadzone 0..0.9 (default 0)"),
    ("--steering-gamma", "steering_gamma", float, "steering curve; >1 = gentler near centre"),
    ("--throttle-deadzone", "throttle_deadzone", float, "throttle deadzone (default 0.02)"),
    ("--brake-deadzone", "brake_deadzone", float, "brake deadzone (default 0.02)"),
    ("--brake-gamma", "brake_gamma", float, "brake curve; >1 = softer initial bite"),
    ("--deadzone-compensation", "osc_deadzone_compensation", float,
     "push steering past VRChat's centre deadzone by this much, 0..0.5 (default: measured)"),
    ("--vrchat-log-dir", "vrchat_log_dir", str,
     "folder with VRChat's output_log_*.txt (default: the normal VRChat folder)"),
    ("--ffb-gain", "ffb_gain", float, "force feedback strength 0..1 (default 0.5)"),
    ("--ffb-rumble-gain", "ffb_rumble_gain", float, "kerb/grass rumble strength 0..1 (default 0.3)"),
    ("--ffb-max", "ffb_max", float, "hard cap on force feedback 0..1 (default 0.8)"),
    ("--ffb-engine-gain", "ffb_engine_gain", float, "engine vibration strength 0..1 (default 0.2)"),
    ("--ffb-engine-hz", "ffb_engine_hz", float, "engine vibration frequency at the redline, Hz (default 60)"),
    ("--ffb-lock-gain", "ffb_lock_gain", float, "brake lock-up vibration strength 0..1 (default 0.35)"),
    ("--ffb-shift-gain", "ffb_shift_gain", float, "gear shift kick strength 0..1 (default 0.35)"),
    ("--ffb-device", "ffb_device_name", str, "use the force feedback device whose name has this text"),
)
INVERT_SETTINGS = ("invert_steering", "invert_throttle", "invert_brake")
SWITCH_SETTINGS = (  # (setting, flag, help) - each also gets a --no-... form
    ("seat_gate", "--seat-gate", "send wheel inputs only while you sit in a car in the world"),
    ("auto_deadzone", "--auto-deadzone", "measure and compensate VRChat's steering deadzone"),
    ("ffb_enabled", "--ffb", "force feedback on the wheelbase"),
    ("ffb_invert", "--ffb-invert", "flip the force feedback direction"),
    ("ffb_window", "--ffb-window", "show the force feedback settings window while driving"),
)

CONTROLS = ("steering", "throttle", "brake", "upshift", "downshift", "clutch", "clutch2")
PEDALS = ("throttle", "brake")
PADDLES = ("upshift", "downshift")
CLUTCHES = ("clutch", "clutch2")     # optional analog clutch paddles (either one works the clutch)
WIZARD_STEPS = (  # (control, title, instruction)
    ("steering", "Steering",
     "Turn the wheel fully LEFT, then fully RIGHT, then let it come back to centre."),
    ("throttle", "Throttle", "Press the THROTTLE pedal fully, then release it."),
    ("brake", "Brake", "Press the BRAKE pedal fully, then release it."),
    ("upshift", "Upshift paddle", "Pull the UPSHIFT paddle  (or press Enter to skip)."),
    ("downshift", "Downshift paddle", "Pull the DOWNSHIFT paddle  (or press Enter to skip)."),
    ("clutch", "Clutch paddle", "Pull a CLUTCH paddle fully, then let it go  (or press Enter to skip)."),
    ("clutch2", "Clutch paddle 2", "Pull the other CLUTCH paddle fully, then let it go  (or press Enter to skip)."),
)

AXIS_NAMES = ("X", "Y", "Z", "R", "U", "V")
HAT_BUTTON_BASE = 128    # hat switches as extra buttons: hat h, direction d = button 129 + 4h + d
MAX_HATS = 4
HAT_DIRECTIONS = ("up", "right", "down", "left")
MAX_BUTTONS = HAT_BUTTON_BASE + 4 * MAX_HATS
WINMM_BUTTONS = 32       # the Windows joystick API only reports buttons 1..32
JOY_RETURNALL = 0xFF
JOYERR_NOERROR = 0
JOY_POV_CENTERED = 0xFFFF
AXIS_CAPS_BITS = (0, 0, 1, 2, 4, 8)  # JOYCAPS_HASZ / HASR / HASU / HASV (X and Y always exist)
MOZA_VENDOR_ID = 0x346E
LOGITECH_VENDOR_ID = 0x046D
APP_VERSION = "1.6.4"          # keep in step with Installer/LegendaryCard-Bridge.iss
OEM_NAME_KEY = r"System\CurrentControlSet\Control\MediaProperties\PrivateProperties\Joystick\OEM"

RETRY_S = 2.0            # how often to look again for a missing controller
MAX_READ_FAILURES = 5    # consecutive failed polls before a device counts as unplugged
WIZARD_POLL_S = 1 / 120
TEST_CYCLE_S = 8.0
NO_CONTROLLER_HELP = (
    "No game controller found. Check the wheelbase is powered on and plugged in - it should\n"
    "be listed in Windows 'Set up USB game controllers' (joy.cpl). "
    "Retrying every %g s, Ctrl+C to quit." % RETRY_S
)

DeviceInfo = namedtuple("DeviceInfo", "id name vid pid num_axes num_buttons has_axis axis_range")
JoyState = namedtuple("JoyState", "axes buttons pov")


class ConfigError(Exception):
    """The config file exists but cannot be used."""


# ----------------------------------------------------------------------------
# Joystick access (winmm)
# ----------------------------------------------------------------------------

class JOYCAPSW(ctypes.Structure):
    """winmm JOYCAPSW: fixed capabilities of one joystick slot (no padding in this layout)."""

    _fields_ = [
        ("wMid", ctypes.c_ushort), ("wPid", ctypes.c_ushort),
        ("szPname", ctypes.c_wchar * 32),
        ("wXmin", ctypes.c_uint), ("wXmax", ctypes.c_uint),
        ("wYmin", ctypes.c_uint), ("wYmax", ctypes.c_uint),
        ("wZmin", ctypes.c_uint), ("wZmax", ctypes.c_uint),
        ("wNumButtons", ctypes.c_uint),
        ("wPeriodMin", ctypes.c_uint), ("wPeriodMax", ctypes.c_uint),
        ("wRmin", ctypes.c_uint), ("wRmax", ctypes.c_uint),
        ("wUmin", ctypes.c_uint), ("wUmax", ctypes.c_uint),
        ("wVmin", ctypes.c_uint), ("wVmax", ctypes.c_uint),
        ("wCaps", ctypes.c_uint), ("wMaxAxes", ctypes.c_uint),
        ("wNumAxes", ctypes.c_uint), ("wMaxButtons", ctypes.c_uint),
        ("szRegKey", ctypes.c_wchar * 32),
        ("szOEMVxD", ctypes.c_wchar * 260),
    ]


class JOYINFOEX(ctypes.Structure):
    """winmm JOYINFOEX: current position of 6 axes, 32 buttons and the POV hat."""

    _fields_ = [(name, ctypes.c_uint) for name in (
        "dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos", "dwUpos", "dwVpos",
        "dwButtons", "dwButtonNumber", "dwPOV", "dwReserved1", "dwReserved2")]


_winmm = None


def winmm():
    """Load winmm.dll once and declare the joystick functions we call."""
    global _winmm
    if _winmm is None:
        if os.name != "nt":
            raise SystemExit("This bridge reads controllers through the Windows joystick API.")
        api = ctypes.WinDLL("winmm")
        api.joyGetNumDevs.restype = ctypes.c_uint
        api.joyGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(JOYCAPSW), ctypes.c_uint]
        api.joyGetDevCapsW.restype = ctypes.c_uint
        api.joyGetPosEx.argtypes = [ctypes.c_uint, ctypes.POINTER(JOYINFOEX)]
        api.joyGetPosEx.restype = ctypes.c_uint
        api.joyConfigChanged.argtypes = [ctypes.c_uint]
        api.joyConfigChanged.restype = ctypes.c_uint
        _winmm = api
    return _winmm


def button_name(number):
    """'button 37' or, for a hat switch direction, 'hat 1 up'."""
    if number > HAT_BUTTON_BASE:
        hat, direction = divmod(number - HAT_BUTTON_BASE - 1, 4)
        return "hat %d %s" % (hat + 1, HAT_DIRECTIONS[direction])
    return "button %d" % number


def pov_buttons(pov, hat=0):
    """The winmm POV angle (hundredths of a degree, JOY_POV_CENTERED = centred) as hat buttons."""
    if pov == JOY_POV_CENTERED or pov > 36000:
        return 0
    mask = 0
    for direction, centre in enumerate((0, 9000, 18000, 27000)):
        off = abs((pov - centre + 18000) % 36000 - 18000)
        if off < 6750:                      # diagonals press both neighbours
            mask |= 1 << (HAT_BUTTON_BASE + 4 * hat + direction)
    return mask


class SdlButtons:
    """All buttons (not just winmm's 32) and hat switches, read through SDL when pysdl2 is there.

    Wheels like the Simagic Zeus report 120 buttons: rotary encoders, funky switches and the
    rest sit above button 32, which the Windows joystick API never shows. Each winmm device is
    matched to an SDL joystick by USB vendor/product id (in order, for identical devices).
    """

    def __init__(self):
        self.sdl = None
        self.failed = False
        self.lock = threading.Lock()
        self.map = {}            # winmm device id -> SDL joystick
        self.key = None
        self.updated = 0.0

    def _ready(self):
        if self.sdl is None and not self.failed:
            try:
                sdl2 = load_sdl2()
                sdl2.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
                if sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_JOYSTICK) != 0:
                    raise FfbError("SDL joystick start failed")
                sdl2.SDL_JoystickEventState(sdl2.SDL_IGNORE)
                self.sdl = sdl2
            except Exception:
                self.failed = True
        return self.sdl is not None

    def refresh(self, devices):
        """Match the winmm devices to SDL joysticks (again, if the device list changed)."""
        key = tuple(sorted((d.id, d.vid, d.pid) for d in devices))
        with self.lock:
            if key == self.key or not self._ready():
                return
            sdl2 = self.sdl
            try:
                for joystick in self.map.values():
                    sdl2.SDL_JoystickClose(joystick)
                self.map = {}
                sdl2.SDL_JoystickUpdate()
                free = list(range(sdl2.SDL_NumJoysticks()))
                for device in sorted(devices, key=lambda d: d.id):
                    for k in free:
                        if (sdl2.SDL_JoystickGetDeviceVendor(k), sdl2.SDL_JoystickGetDeviceProduct(k)) == (
                                device.vid, device.pid):
                            joystick = sdl2.SDL_JoystickOpen(k)
                            if joystick:
                                self.map[device.id] = joystick
                                free.remove(k)
                            break
                self.key = key
            except Exception:
                self.map, self.key = {}, None

    def buttons(self, dev_id):
        """Bit n-1 = button n (1..128), hats above HAT_BUTTON_BASE; None if SDL can't read it."""
        with self.lock:
            joystick = self.map.get(dev_id)
            if joystick is None:
                return None
            sdl2 = self.sdl
            try:
                now = time.perf_counter()
                if now - self.updated > 0.002:              # one SDL update per poll round
                    sdl2.SDL_JoystickUpdate()
                    self.updated = now
                if not sdl2.SDL_JoystickGetAttached(joystick):
                    return None
                mask = 0
                for b in range(min(sdl2.SDL_JoystickNumButtons(joystick), HAT_BUTTON_BASE)):
                    if sdl2.SDL_JoystickGetButton(joystick, b):
                        mask |= 1 << b
                for h in range(min(sdl2.SDL_JoystickNumHats(joystick), MAX_HATS)):
                    value = sdl2.SDL_JoystickGetHat(joystick, h)
                    for d, bit in enumerate((1, 2, 4, 8)):      # SDL_HAT_UP / RIGHT / DOWN / LEFT
                        if value & bit:
                            mask |= 1 << (HAT_BUTTON_BASE + 4 * h + d)
                return mask
            except Exception:
                return None


SDL_BUTTONS = SdlButtons()


def read_joystick(dev_id):
    """Poll one joystick; returns JoyState(axes, buttons, pov), or None if it is not answering.

    buttons is a bit mask: bit n-1 = button n. Buttons above 32 and hat switches (as buttons
    above HAT_BUTTON_BASE) come from SDL when it is available; otherwise winmm's 32 buttons
    and its POV hat.
    """
    info = JOYINFOEX()
    info.dwSize = ctypes.sizeof(JOYINFOEX)
    info.dwFlags = JOY_RETURNALL
    if winmm().joyGetPosEx(dev_id, ctypes.byref(info)) != JOYERR_NOERROR:
        return None
    axes = (info.dwXpos, info.dwYpos, info.dwZpos, info.dwRpos, info.dwUpos, info.dwVpos)
    extra = SDL_BUTTONS.buttons(dev_id)
    buttons = info.dwButtons | (extra if extra is not None else pov_buttons(info.dwPOV))
    return JoyState(axes, buttons, info.dwPOV)


def registry_device_name(vid, pid):
    """Return the friendly name Windows stores for a VID/PID pair, or '' if there is none."""
    if winreg is None:
        return ""
    sub_key = "%s\\VID_%04X&PID_%04X" % (OEM_NAME_KEY, vid, pid)
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, sub_key) as key:
                name = winreg.QueryValueEx(key, "OEMName")[0]
        except OSError:
            continue
        if isinstance(name, str) and name.strip():
            return name.strip()
    return ""


def get_device(dev_id):
    """Describe the controller in joystick slot dev_id, or return None if the slot is empty."""
    if read_joystick(dev_id) is None:
        return None
    caps = JOYCAPSW()
    if winmm().joyGetDevCapsW(dev_id, ctypes.byref(caps), ctypes.sizeof(caps)) != JOYERR_NOERROR:
        return None
    name = (registry_device_name(caps.wMid, caps.wPid) or caps.szPname.strip()
            or "Game controller %d" % dev_id)
    ranges = []
    for axis in AXIS_NAMES:
        low, high = getattr(caps, "w%smin" % axis), getattr(caps, "w%smax" % axis)
        ranges.append((low, high) if high > low else (0, 65535))
    has_axis = tuple(bits == 0 or bool(caps.wCaps & bits) for bits in AXIS_CAPS_BITS)
    return DeviceInfo(dev_id, name, caps.wMid, caps.wPid, caps.wNumAxes, caps.wNumButtons,
                      has_axis, tuple(ranges))


def enumerate_devices(rescan=False):
    """List every connected controller. rescan first asks Windows to re-read its joystick list."""
    api = winmm()
    if rescan:
        api.joyConfigChanged(0)
    devices = (get_device(dev_id) for dev_id in range(api.joyGetNumDevs()))
    found = [device for device in devices if device is not None]
    SDL_BUTTONS.refresh(found)
    return found


def device_ref(device):
    """The part of a DeviceInfo that is saved in the config to find the device again later."""
    return {"name": device.name, "vid": device.vid, "pid": device.pid, "id": device.id}


def device_label(ref):
    """Readable name for a DeviceInfo or a saved device reference."""
    ref = ref if isinstance(ref, dict) else device_ref(ref)
    return "%s (VID_%04X&PID_%04X)" % (ref["name"], ref["vid"], ref["pid"])


def find_device(ref, devices):
    """Match a saved device reference to a connected controller (slot numbers can change)."""
    matches = [d for d in devices if (d.vid, d.pid) == (ref["vid"], ref["pid"])]
    for device in matches:
        if device.id == ref["id"]:
            return device
    return matches[0] if matches else None


def describe_device(device):
    """Slot, name, IDs and axis/button counts of a controller, on one line."""
    moza = device.vid == MOZA_VENDOR_ID or "moza" in device.name.lower()
    return "[%d] %s axes=%d buttons=%d%s" % (
        device.id, device_label(device), device.num_axes, device.num_buttons,
        " <Moza>" if moza else "")


def format_raw(device, state):
    """describe_device() plus the current raw values (used by --list and --monitor)."""
    head = describe_device(device)
    if state is None:
        return head + " | not responding"
    axes = " ".join("%s=%5d" % (name, value) for name, value, present
                    in zip(AXIS_NAMES, state.axes, device.has_axis) if present)
    pov = "-" if state.pov == JOY_POV_CENTERED else "%g" % (state.pov / 100)
    down = ",".join(button_name(n + 1).replace("button ", "") for n in range(MAX_BUTTONS)
                    if state.buttons >> n & 1) or "-"
    return "%s | %s POV=%s pressed=%s" % (head, axes, pov, down)


# ----------------------------------------------------------------------------
# OSC over UDP
# ----------------------------------------------------------------------------

def osc_string(text):
    """Encode an OSC string: ASCII, null-terminated, padded to a multiple of 4 bytes."""
    data = text.encode("ascii") + b"\0"
    return data + b"\0" * (-len(data) % 4)


def osc_message(address, value):
    """Build an OSC 1.0 message with one argument: float32 for floats, int32 for ints/bools."""
    if isinstance(value, float):
        return osc_string(address) + osc_string(",f") + struct.pack(">f", value)
    return osc_string(address) + osc_string(",i") + struct.pack(">i", int(value))


def osc_decode(packet):
    """Decode a one-argument OSC message into (address, type tag, value). Used by --selftest."""
    def read_string(offset):
        end = packet.index(b"\0", offset)
        return packet[offset:end].decode("ascii"), (end + 4) & ~3

    address, offset = read_string(0)
    tag, offset = read_string(offset)
    if tag not in (",f", ",i"):
        raise ValueError("unsupported OSC type tag %r" % tag)
    return address, tag, struct.unpack_from(">" + tag[1], packet, offset)[0]


class OscSender:
    """UDP sender that remembers what VRChat last heard, so it can resend and always zero."""

    def __init__(self, host, port, keepalive_s=0.25):
        """Open a UDP socket aimed at host:port."""
        family, _type, _proto, _name, target = socket.getaddrinfo(
            host, port, type=socket.SOCK_DGRAM)[0]
        self.sock = socket.socket(family, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.target = target
        self.keepalive_s = keepalive_s
        self.lock = threading.Lock()   # the console-close handler runs on another thread
        self.closed = False
        self.last = {}                 # address -> (value, time sent)
        self.sent = 0
        self.listening = None          # None = unknown, False = port refused our packets
        self._rate = (time.perf_counter(), 0, 0.0)
        self._listener_check = (0.0, 0)

    def _transmit(self, packet):
        """Put one packet on the wire (caller holds the lock); False if the OS refused it."""
        try:
            self.sock.sendto(packet, self.target)
        except OSError:
            return False
        self.sent += 1
        return True

    def send(self, address, value, now=None):
        """Send one message unconditionally and remember it. Does nothing once closed."""
        packet = osc_message(address, value)
        with self.lock:
            if self.closed:
                return False
            self.last[address] = (value, time.perf_counter() if now is None else now)
            return self._transmit(packet)

    def update(self, address, value, now):
        """Send value if it changed since the last send or the keep-alive interval has passed."""
        if isinstance(value, float):
            value = round(value, 4) + 0.0   # + 0.0 turns -0.0 into 0.0
        last = self.last.get(address)
        if last is None or last[0] != value or now - last[1] >= self.keepalive_s:
            self.send(address, value, now)

    def zero_all(self):
        """Send 0 on every channel now (at start-up and whenever a controller is lost)."""
        for address, zero in ZERO_VALUES:
            self.send(address, zero)

    def close(self):
        """Final zeros (sent twice - UDP is unacknowledged), then stop. Safe to call repeatedly."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            for _ in range(2):
                for address, zero in ZERO_VALUES:
                    self._transmit(osc_message(address, zero))
            self.sock.close()

    def packets_per_second(self, now):
        """Send rate, re-measured once a second."""
        mark_time, mark_count, rate = self._rate
        if now - mark_time >= 1.0:
            rate = (self.sent - mark_count) / (now - mark_time)
            self._rate = (now, self.sent, rate)
        return rate

    def listener_news(self, now):
        """Once a second, check for a listener; return a message when that changes, else None.

        Windows reports a UDP packet sent to a closed local port as a "connection reset" on
        the next read from the same socket - the only feedback UDP offers.
        """
        next_check, sent_at_check = self._listener_check
        if now < next_check:
            return None
        self._listener_check = (now + 1.0, self.sent)
        refused = False
        with self.lock:
            if self.closed:
                return None
            for _ in range(512):
                try:
                    self.sock.recvfrom(2048)
                except ConnectionResetError:
                    refused = True
                except OSError:        # nothing (more) waiting
                    break
        if refused:
            state = False
        else:
            state = True if self.sent > sent_at_check else self.listening
        was, self.listening = self.listening, state
        where = "%s:%d" % (self.target[0], self.target[1])
        if state is False and was is not False:
            return ("Warning: nothing is listening on %s - is VRChat running with OSC enabled?"
                    % where)
        if state is True and was is False:
            return "OSC: something is now listening on %s." % where
        return None


# ----------------------------------------------------------------------------
# Control maths
# ----------------------------------------------------------------------------

def clamp(value, low, high):
    """Limit value to low..high."""
    return max(low, min(high, value))


def apply_deadzone(amount, deadzone):
    """Remove a deadzone from a 0..1 amount and rescale the rest back to 0..1."""
    if amount <= deadzone:
        return 0.0
    return (amount - deadzone) / (1.0 - deadzone)


def steering_value(raw, binding, settings):
    """Map a raw wheel reading to -1 (full left) .. +1 (full right)."""
    offset = raw - binding["center"]
    to_right = binding["right"] - binding["center"]
    to_left = binding["left"] - binding["center"]
    if offset * to_right > 0:
        turn = offset / to_right
    elif offset * to_left > 0:
        turn = -offset / to_left
    else:
        turn = 0.0
    turn = clamp(turn / settings["steering_range_fraction"], -1.0, 1.0)
    size = apply_deadzone(abs(turn), settings["steering_deadzone"]) ** settings["steering_gamma"]
    value = math.copysign(size, turn)
    return -value if settings["invert_steering"] else value


def pedal_value(raw, binding, deadzone, gamma=1.0, invert=False):
    """Map a raw pedal reading to 0 (released) .. 1 (fully pressed) using its calibration."""
    amount = (raw - binding["rest"]) / (binding["pressed"] - binding["rest"])
    amount = clamp(amount, 0.0, 1.0)
    if invert:
        amount = 1.0 - amount
    return apply_deadzone(amount, deadzone) ** gamma


def read_controls(config, ids, states):
    """Turn raw controller states into (steer, throttle, brake, upshift, downshift)."""
    bindings = config["bindings"]

    def axis(control):
        return states[ids[control]].axes[AXIS_NAMES.index(bindings[control]["axis"])]

    def pressed(control):
        if bindings[control] is None:
            return False
        return bool(states[ids[control]].buttons >> (bindings[control]["button"] - 1) & 1)

    steer = throttle = brake = 0.0
    if bindings["steering"]:
        steer = steering_value(axis("steering"), bindings["steering"], config)
    if bindings["throttle"]:
        throttle = pedal_value(axis("throttle"), bindings["throttle"],
                               config["throttle_deadzone"], 1.0, config["invert_throttle"])
    if bindings["brake"]:
        brake = pedal_value(axis("brake"), bindings["brake"], config["brake_deadzone"],
                            config["brake_gamma"], config["invert_brake"])
    return steer, throttle, brake, pressed("upshift"), pressed("downshift")


def read_commands(config, cmd_ids, states):
    """Keys of the wheel-button commands held right now."""
    held = set()
    for key, binding in (config.get("commands") or {}).items():
        device = cmd_ids.get(key)
        state = states.get(device) if device is not None else None
        if binding and state is not None and state.buttons >> (binding["button"] - 1) & 1:
            held.add(key)
    return held


def clutch_pressed(config, ids, states):
    """True while any bound clutch paddle is pulled past CLUTCH_ON."""
    for control in CLUTCHES:
        binding = config["bindings"].get(control)
        state = states.get(ids.get(control)) if binding and control in ids else None
        if state is not None and pedal_value(state.axes[AXIS_NAMES.index(binding["axis"])], binding,
                                             0.0) >= CLUTCH_ON:
            return True
    return False


def command_frames(number):
    """The 3-bit frames of one command: "all three" (start), then the symbols hi and lo (1..6),
    each followed by a release. The world decodes (hi - 1) * 6 + lo (CarController.CmdBit)."""
    hi, lo = (number - 1) // CMD_BASE + 1, (number - 1) % CMD_BASE + 1
    return [CMD_START, 0, hi, 0, lo, 0]


class CommandChannel:
    """Wheel-button commands to the world over OSC Grab left / Grab right / Drop left (3 bits).

    VRChat only lets OSC press a fixed set of inputs, and the world can read just a few of them, so
    each command is sent as a short sequence of 3-bit patterns (command_frames), each held for
    CMD_FRAME_S. A new press queues its command; +/- buttons repeat while held.
    """

    def __init__(self, sender, frame_s=CMD_FRAME_S):
        self.sender = sender
        self.frame_s = frame_s
        self.queue = []
        self.frames = []
        self.frame_at = -1e9
        self.mask = 0
        self.held = {}         # key -> time of its next repeat
        self.count = 0

    def step(self, pressed, now):
        """Follow the held command buttons (a set of keys) and play the frames."""
        for key in list(self.held):
            if key not in pressed:
                del self.held[key]
        for key in pressed:
            spec = COMMAND_BY_KEY.get(key)
            if spec is None:
                continue
            if key not in self.held:
                self.held[key] = now + CMD_REPEAT_DELAY_S
                self._queue(spec[2])
            elif spec[3] and now >= self.held[key]:
                self.held[key] = now + CMD_REPEAT_S
                self._queue(spec[2])
        if now - self.frame_at < self.frame_s:
            return
        if not self.frames and self.queue:
            self.frames = command_frames(self.queue.pop(0))
            self.count += 1
        if self.frames:
            self._set(self.frames.pop(0), now)
            self.frame_at = now

    def _queue(self, number):
        if len(self.queue) < CMD_QUEUE_MAX:
            self.queue.append(number)

    def _set(self, mask, now):
        for bit, address in enumerate(OSC_CMD_BITS):
            on = mask >> bit & 1
            if on != (self.mask >> bit & 1):
                self.sender.send(address, on, now)
        self.mask = mask

    def busy(self):
        """True while a command is being sent or waiting."""
        return bool(self.frames or self.queue or self.mask)

    def reset(self):
        """Forget everything (the caller releases the OSC lines)."""
        self.queue, self.frames, self.held, self.mask = [], [], {}, 0


class ShiftButton:
    """Press/release state of one paddle, stretched so every pulse is long enough to be seen."""

    def __init__(self, min_pulse_s):
        """min_pulse_s is the shortest time the button stays in either state."""
        self.min_pulse_s = min_pulse_s
        self.sent = False
        self.changed_at = -1e9
        self.count = 0

    def step(self, pressed, now):
        """Follow the paddle, but never flip sooner than min_pulse_s after the last flip."""
        if pressed != self.sent and now - self.changed_at >= self.min_pulse_s:
            self.sent, self.changed_at = pressed, now
            if pressed:
                self.count += 1
        return self.sent


class CarOutput:
    """The four OSC channels of the car, fed from driver inputs."""

    def __init__(self, sender, min_pulse_s):
        """Wrap an OscSender; min_pulse_s is the minimum shift-button pulse length."""
        self.sender = sender
        self.up = ShiftButton(min_pulse_s)
        self.down = ShiftButton(min_pulse_s)
        self.cmd = CommandChannel(sender)

    def apply(self, steer, throttle, brake, upshift, downshift, now, drive=None, commands=()):
        """Send whatever changed (or is due a keep-alive) for the current driver inputs.

        drive, if given, replaces throttle - brake (used by the deadzone compensation);
        commands is the set of wheel-button command keys held now ("clutch" = clutch paddle).
        """
        if drive is None:
            drive = throttle - brake
        self.sender.update(OSC_STEER, float(steer), now)
        self.sender.update(OSC_DRIVE, clamp(float(drive), -1.0, 1.0), now)
        self.sender.update(OSC_UPSHIFT, int(self.up.step(upshift, now)), now)
        self.sender.update(OSC_DOWNSHIFT, int(self.down.step(downshift, now)), now)
        self.sender.update(OSC_CLUTCH, int("clutch" in commands), now)
        self.cmd.step(set(commands), now)

    def zero(self):
        """Release everything immediately."""
        self.up.sent = self.down.sent = False
        self.cmd.reset()
        self.sender.zero_all()


# ----------------------------------------------------------------------------
# VRChat log link: the world writes "[LSFFB] ..." lines into VRChat's log file
# ----------------------------------------------------------------------------

LOG_TOKEN = "[LSFFB]"
SEAT_TOKEN = "[LSSEAT]"
SEAT_TIMEOUT_S = 3.0         # the world repeats "[LSSEAT] 1" every second while you are seated
LOG_PATTERN = "output_log_*.txt"
LOG_SCAN_S = 1.0             # how often to look for a newer log file
SEQ_WRAP = 1000000
FFB_STOP = "stop"            # parse result of "[LSFFB] 0"
FFB_BAD = "bad"              # parse result of a malformed [LSFFB] line
SURFACE_KERB, SURFACE_GRASS, SURFACE_AIR = 1, 2, 4
FfbSample = namedtuple("FfbSample", "seq torque rumble speed sx sy surface rpm redline throttle lock shifts",
                       defaults=(0.0, 0.0, 0.0, 0.0, -1))
SHIFT_WRAP = 1000            # the world sends its gear-change count modulo this


def parse_ffb_line(line):
    """Parse one log line: None (not ours), FFB_STOP, FFB_BAD or an FfbSample.

    Format (after VRChat's own prefix):
        [LSFFB] 1 <seq> <torque_milli> <rumble_milli> <speed_cm_s> <sx_milli> <sy_milli> <surface>
                  [<engine_rpm> <redline_rpm> <throttle_milli> [<lock_milli> [<shifts>]]]
        [LSFFB] 0          (force feedback stopped)
    torque is -1..1 (+ = rim pulled clockwise), rumble 0..1, speed in m/s, sx/sy -1..1,
    throttle 0..1, lock 0..1 (brakes nearing lock-up), shifts = gear changes so far (mod 1000).
    The engine, lock and shift fields are optional (older worlds: 0 = no engine / lock-up
    vibration, shifts -1 = no shift kick); fields after them are ignored.
    """
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    start = line.find(LOG_TOKEN)
    if start < 0:
        return None
    fields = line[start + len(LOG_TOKEN):].split()
    try:
        version = int(fields[0])
        if version == 0:
            return FFB_STOP
        if version != 1 or len(fields) < 8:
            return FFB_BAD
        seq, torque, rumble, speed, sx, sy, surface = (int(f) for f in fields[1:8])
    except (IndexError, ValueError):
        return FFB_BAD
    extra = [0, 0, 0, 0, -1]
    try:
        if len(fields) >= 11:
            extra[:3] = (int(f) for f in fields[8:11])
        if len(fields) >= 12:
            extra[3] = int(fields[11])
        if len(fields) >= 13:
            extra[4] = int(fields[12]) % SHIFT_WRAP
    except ValueError:
        extra = [0, 0, 0, 0, -1]
    rpm, redline, throttle, lock, shifts = extra
    return FfbSample(seq % SEQ_WRAP, clamp(torque / 1000.0, -1.0, 1.0),
                     clamp(rumble / 1000.0, 0.0, 1.0), speed / 100.0,
                     clamp(sx / 1000.0, -1.0, 1.0), clamp(sy / 1000.0, -1.0, 1.0), surface,
                     clamp(float(rpm), 0.0, 30000.0), clamp(float(redline), 0.0, 30000.0),
                     clamp(throttle / 1000.0, 0.0, 1.0), clamp(lock / 1000.0, 0.0, 1.0), shifts)


def parse_seat_line(line):
    """Parse one log line: None (not ours), True ("[LSSEAT] 1 ..."), False ("[LSSEAT] 0") or FFB_BAD."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    start = line.find(SEAT_TOKEN)
    if start < 0:
        return None
    fields = line[start + len(SEAT_TOKEN):].split()
    if not fields or fields[0] not in ("0", "1"):
        return FFB_BAD
    return fields[0] == "1"


def default_log_dir():
    """Where VRChat writes output_log_*.txt."""
    home = os.environ.get("USERPROFILE") or str(Path.home())
    return Path(home) / "AppData" / "LocalLow" / "VRChat" / "VRChat"


def created_time(stat):
    """File creation time (Windows) or the closest thing the OS offers."""
    return getattr(stat, "st_birthtime", None) or stat.st_ctime


def open_shared(path):
    """Open a file read-only without stopping its writer from writing, renaming or deleting it."""
    if os.name == "nt" and msvcrt is not None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint,
                                         ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                         ctypes.c_void_p]
        kernel32.CreateFileW.restype = ctypes.c_void_p
        # GENERIC_READ, FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
        handle = kernel32.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x80, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        return os.fdopen(fd, "rb", buffering=0)
    return open(path, "rb", buffering=0)


class LogFollower:
    """Follow the newest VRChat log file like 'tail -f' and return the complete lines with a token.

    The newest file (by modification time) is followed as it grows; when VRChat starts again and
    a newer file appears, the rest of the old one is read and the new one is read from its start.
    A file that already existed when we started is read from its end (no stale lines).
    """

    def __init__(self, directory, token=(LOG_TOKEN, SEAT_TOKEN), scan_s=LOG_SCAN_S):
        """directory holds VRChat's output_log_*.txt files; token is one marker or a tuple of them."""
        self.directory = Path(directory)
        tokens = (token,) if isinstance(token, str) else tuple(token)
        self.tokens = tuple(t.encode("ascii") for t in tokens)
        self.scan_s = scan_s
        self.started = time.time()
        self.file = None
        self.path = None
        self.created = 0.0
        self.pos = 0
        self.buffer = b""
        self.skip_partial = False
        self.next_scan = 0.0
        self.switches = 0

    def close(self):
        """Stop following the current file."""
        if self.file is not None:
            try:
                self.file.close()
            except OSError:
                pass
        self.file = None
        self.buffer = b""

    def _newest(self):
        """(path, stat) of the newest log file, or None."""
        best = None
        try:
            candidates = list(self.directory.glob(LOG_PATTERN))
        except OSError:
            return None
        for path in candidates:
            try:
                stat = path.stat()
            except OSError:
                continue
            key = (stat.st_mtime, path.name)
            if best is None or key > best[0]:
                best = (key, path, stat)
        return best and best[1:]

    def _open(self, path, stat, from_start):
        """Start following path (from its start, or from its end)."""
        try:
            handle = open_shared(path)
            end = os.fstat(handle.fileno()).st_size
            self.skip_partial = False
            if from_start or end == 0:
                self.pos = 0
            else:
                handle.seek(end - 1)
                self.skip_partial = handle.read(1) != b"\n"  # we start in the middle of a line
                self.pos = end
        except OSError:
            return
        self.file, self.path, self.created = handle, path, created_time(stat)
        self.buffer = b""

    def _scan(self, lines):
        """Switch to a newer log file if there is one."""
        found = self._newest()
        if found is None:
            return
        path, stat = found
        if self.file is not None and path == self.path:
            return
        if self.path is None:     # first file: from its start only if VRChat began it after us
            from_start = created_time(stat) > self.started
        elif path == self.path:   # reopening after a read error: carry on at its end
            from_start = False
        elif created_time(stat) < self.created:
            return               # an older file was touched (e.g. a second VRChat): stay
        else:
            if self.file is not None:
                self._read(lines)                 # finish the old file first
                self.close()
            self.switches += 1
            from_start = True
        self._open(path, stat, from_start)

    def _read(self, lines):
        """Append the new complete token lines of the current file to lines."""
        try:
            size = os.fstat(self.file.fileno()).st_size
            if size < self.pos:              # the file was truncated: start again
                self.file.seek(0)
                self.pos, self.buffer, self.skip_partial = 0, b"", False
            chunk = self.file.read(min(size - self.pos, 4 << 20)) if size > self.pos else b""
        except (OSError, ValueError):
            self.close()
            return
        if not chunk:
            return
        self.pos += len(chunk)
        parts = (self.buffer + chunk).split(b"\n")
        self.buffer = parts.pop()            # partial last line: wait for the rest
        if len(self.buffer) > 1 << 16:
            self.buffer = b""
        if self.skip_partial and parts:
            parts.pop(0)
            self.skip_partial = False
        for raw in parts:
            if any(t in raw for t in self.tokens):
                lines.append(raw.decode("utf-8", "replace").strip())

    def poll(self, now):
        """Return the new complete lines that contain the token (call often)."""
        lines = []
        if self.file is None or now >= self.next_scan:
            self.next_scan = now + self.scan_s
            self._scan(lines)
        if self.file is not None:
            self._read(lines)
        return lines


class WorldLink:
    """[LSFFB] messages from the world, with line rate / age / loss statistics."""

    def __init__(self, follower):
        """follower is a LogFollower (or anything with poll(now) -> lines)."""
        self.follower = follower
        self.lines = 0
        self.bad = 0
        self.lost = 0
        self.last_seq = None
        self.last_line_at = None
        self.sample = None
        self.sample_at = None
        self.stopped = False
        self._rate = (None, 0, 0.0)
        self.seated = False
        self.seat_at = None

    def in_car(self, now):
        """True while the world says you sit in a car (a "[LSSEAT] 1" line in the last few seconds)."""
        return self.seated and self.seat_at is not None and now - self.seat_at <= SEAT_TIMEOUT_S

    def poll(self, now):
        """Read new lines; returns the parsed events (FfbSample or FFB_STOP) in order."""
        events = []
        for text in self.follower.poll(now):
            seat = parse_seat_line(text)
            if seat is not None:
                if seat != FFB_BAD:
                    self.seated, self.seat_at = seat, now
                continue
            event = parse_ffb_line(text)
            if event is None:
                continue
            if event == FFB_BAD:
                self.bad += 1
                continue
            self.lines += 1
            self.last_line_at = now
            if event == FFB_STOP:
                self.stopped = True
                self.last_seq = None
            else:
                if self.last_seq is not None:
                    gap = (event.seq - self.last_seq) % SEQ_WRAP
                    if 1 < gap < 1000:
                        self.lost += gap - 1
                self.last_seq = event.seq
                self.stopped = False
                self.sample, self.sample_at = event, now
            events.append(event)
        return events

    def rate(self, now):
        """[LSFFB] lines per second, re-measured once a second."""
        mark, count, rate = self._rate
        if mark is None:
            self._rate = (now, self.lines, 0.0)
        elif now - mark >= 1.0:
            rate = (self.lines - count) / (now - mark)
            self._rate = (now, self.lines, rate)
        return rate

    def age_ms(self, now):
        """Milliseconds since the last [LSFFB] line arrived (None if none yet)."""
        return None if self.last_line_at is None else (now - self.last_line_at) * 1000.0

    def file_name(self):
        """Name of the log file being followed, or ''."""
        path = getattr(self.follower, "path", None)
        return path.name if path is not None else ""


# ----------------------------------------------------------------------------
# VRChat steering deadzone: compensation and measurement
# ----------------------------------------------------------------------------

COMP_EPSILON = 0.002         # |steering| at or below this is sent as exactly 0
COMP_STEP = 0.01             # hotkey step
DZ_BIN = 0.005               # measurement resolution
DeadzoneEstimate = namedtuple("DeadzoneEstimate", "d mode radial confident points slope")


def compensate(x, c):
    """Push x past a deadzone c: sign(x) * (c + (1 - c) * |x|); 0 stays exactly 0."""
    if c <= 0.0:
        return x
    if abs(x) <= COMP_EPSILON:
        return 0.0
    return math.copysign(min(1.0, c + (1.0 - c) * abs(x)), x)


def compensate_vector(h, v, c):
    """compensate() for a deadzone on the length of (h, v) (a 'radial' stick deadzone)."""
    if c <= 0.0:
        return h, v
    length = math.hypot(h, v)
    if length <= COMP_EPSILON:
        return 0.0, 0.0
    scale = (c + (1.0 - c) * length) / length
    return clamp(h * scale, -1.0, 1.0), clamp(v * scale, -1.0, 1.0)


def vrchat_model(sent, d, mode):
    """What a deadzone d of the given mode turns a sent value into (for tests)."""
    size = abs(sent)
    if size <= d:
        return 0.0
    return math.copysign(size if mode == "clip" else (size - d) / (1.0 - d), sent)


def median(values):
    """Median of a non-empty sequence."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


class DeadzoneMeter:
    """Pair what the bridge sent with what the world says it received, and estimate VRChat's
    deadzone d and whether VRChat rescales ((|s| - d) / (1 - d)) or just clips (|s| beyond d).

    Only pairs where the sent value had been steady for steady_s (plus the measured log
    latency) are used, so smoothing and delays do not distort the result.
    """

    def __init__(self, steady_s=0.15, tolerance=0.004, default_latency=0.06):
        """tolerance is how much the sent value may wobble and still count as steady."""
        self.steady_s = steady_s
        self.tolerance = tolerance
        self.default_latency = default_latency
        self.history = deque()            # (time, sent steering, sent vertical)
        self.bins = {}                    # bin -> deque of (|sent|, |received|), vertical ~ 0
        self.with_vertical = deque(maxlen=300)   # (|sent h|, |sent v|, |received h|)
        self.recent = deque(maxlen=4)     # last received steering values
        self.onsets = deque(maxlen=20)    # times the sent steering started to move
        self.latencies = deque(maxlen=15)
        self.pairs = 0
        self.sign_mismatch = 0
        self._steady = (None, 0.0)

    @property
    def latency(self):
        """Measured send -> log latency (median), or the default until measured."""
        if len(self.latencies) < 3:
            return self.default_latency
        return median(self.latencies)

    @property
    def latency_measured(self):
        """True once the latency comes from measurements."""
        return len(self.latencies) >= 3

    def note_sent(self, h, v, now):
        """Record the steering / vertical values just sent (call every tick)."""
        self.history.append((now, h, v))
        while self.history and self.history[0][0] < now - 3.0:
            self.history.popleft()
        value, since = self._steady
        if value is None or abs(h - value) > 0.01:
            if value is not None and now - since >= 0.1:
                self.onsets.append(now)
            self._steady = (h, now)

    def _sent_during(self, start, end):
        """(steering values, vertical values) sent between start and end, or None if unknown."""
        if not self.history or self.history[0][0] > start:
            return None
        hs, vs, held = [], [], None
        for when, h, v in self.history:
            if when < start:
                held = (h, v)
                continue
            if when > end:
                break
            hs.append(h)
            vs.append(v)
        if held is not None:
            hs.append(held[0])
            vs.append(held[1])
        return (hs, vs) if len(hs) >= 2 else None

    def note_received(self, sample, now):
        """Fold in one received sample (sx/sy); returns True if it became a measurement pair."""
        rh = sample.sx
        before = list(self.recent)
        self.recent.append(rh)
        # Latency: the received value starts to move after sitting still away from the
        # deadzone -> time since the sent value started to move.
        if (len(before) >= 3 and abs(before[-1]) >= 0.02
                and max(before[-3:]) - min(before[-3:]) <= 0.006 and abs(rh - before[-1]) > 0.01):
            moved = [t for t in self.onsets if 0.0 <= now - t <= 1.5]
            if moved:
                self.latencies.append(now - moved[-1])
        # The world sampled the input somewhere between ~latency ago and now, so the sent value
        # must have been steady for steady_s before that and stayed so until now.
        sent = self._sent_during(now - self.latency - self.steady_s, now)
        if sent is None:
            return False
        hs, vs = sent
        if max(hs) - min(hs) > self.tolerance or max(vs) - min(vs) > self.tolerance:
            return False
        if before and abs(rh - before[-1]) > 2 * self.tolerance + 0.001:
            return False                      # the received value is still settling
        sh, sv = sum(hs) / len(hs), sum(vs) / len(vs)
        size, got = abs(sh), abs(rh)
        if size < 0.001:
            return False
        if got > 0.0015 and (rh > 0) != (sh > 0):
            self.sign_mismatch += 1
            return False
        if abs(sv) < 0.02:
            self.bins.setdefault(int(round(size / DZ_BIN)), deque(maxlen=8)).append((size, got))
        elif abs(sv) >= 0.15:
            self.with_vertical.append((size, abs(sv), got))
        else:
            return False
        self.pairs += 1
        return True

    def estimate(self):
        """DeadzoneEstimate from the pairs so far (d None while there is too little data)."""
        points = [(sum(a for a, _ in q) / len(q), sum(b for _, b in q) / len(q))
                  for q in self.bins.values() if q]
        nonzero = [p for p in points if p[1] >= 0.004]
        zero = [p for p in points if p[1] < 0.002 and p[0] > 0.003]
        zero_max = max((a for a, _ in zero), default=0.0)
        above = [p for p in nonzero if p[0] > zero_max]
        nonzero_min = min((a for a, _ in above), default=None)
        fit = [p for p in nonzero if 0.01 <= p[1] <= 0.95 and p[0] <= 0.95]
        slope = intercept = rms = None
        span = (max(a for a, _ in fit) - min(a for a, _ in fit)) if fit else 0.0
        if len(fit) >= 4 and span >= 0.06:
            n = len(fit)
            mean_a = sum(a for a, _ in fit) / n
            mean_b = sum(b for _, b in fit) / n
            sxx = sum((a - mean_a) ** 2 for a, _ in fit)
            slope = sum((a - mean_a) * (b - mean_b) for a, b in fit) / sxx
            intercept = mean_b - slope * mean_a
            rms = math.sqrt(sum((b - slope * a - intercept) ** 2 for a, b in fit) / n)
        if slope is not None and slope > 1.025 and -intercept / slope > 0.01:
            d, mode = -intercept / slope, "rescale"
            confident = (len(fit) >= 5 and span >= 0.1 and rms < 0.02
                         and zero_max <= d + 0.03)
        elif zero_max > 0.01 and nonzero_min is not None:
            d, mode = (zero_max + nonzero_min) / 2.0, "clip"
            confident = (len(zero) >= 2 and len(above) >= 3 and nonzero_min - zero_max <= 0.03
                         and slope is not None and abs(slope - 1.0) <= 0.05)
        elif slope is not None and nonzero_min is not None:
            d, mode = 0.0, "none"
            confident = nonzero_min <= 0.025 and abs(slope - 1.0) <= 0.05 and len(fit) >= 5
        else:
            return DeadzoneEstimate(None, "measuring", False, False, len(points), slope)
        d = clamp(d, 0.0, 0.5)
        radial = False
        if mode != "none" and d >= 0.02:
            # With the vertical channel well outside the deadzone, small steering values get
            # through if VRChat's deadzone works on the (horizontal, vertical) length.
            small = [(a, b) for a, v, b in self.with_vertical
                     if 0.005 < a < 0.8 * d and v >= max(0.15, 2 * d)]
            radial = len(small) >= 5 and sum(b > 0.3 * a for a, b in small) >= 0.7 * len(small)
        return DeadzoneEstimate(d, mode, radial, confident, len(points), slope)


def describe_estimate(est):
    """Short text for a DeadzoneEstimate."""
    if est is None or est.d is None:
        return "measuring (%d pts)" % (est.points if est else 0)
    if est.mode == "none":
        return "none%s" % ("" if est.confident else "?")
    return "%.3f %s%s%s" % (est.d, est.mode, " radial" if est.radial else "",
                            "" if est.confident else "?")


def save_settings_to_file(path, updates):
    """Change a few settings in the config file, leaving everything else as it is."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return False
        data.update(updates)
        temp = Path(path).with_name(Path(path).name + ".tmp")
        temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
        return True
    except (OSError, ValueError):
        return False


class DeadzoneControl:
    """The compensation value in use: from the config, auto-measured, or set with hotkeys."""

    def __init__(self, settings, config_path=None):
        """config_path is where measured / saved values go (None = never save)."""
        self.value = float(settings["osc_deadzone_compensation"])
        self.radial = bool(settings["osc_deadzone_radial"])
        self.auto = bool(settings["auto_deadzone"])
        self.path = config_path
        self.saved = (self.value, self.radial)
        self.last_save = -1e9
        self.source = "config"

    def apply(self, steer, drive):
        """Compensated (steering, drive) to send."""
        if self.radial:
            return compensate_vector(steer, drive, self.value)
        return compensate(steer, self.value), drive

    def follow(self, est, now):
        """Adopt a confident measurement when auto mode is on; saves it (at most every 10 s)."""
        if not self.auto or est is None or not est.confident or est.d is None:
            return None
        target = clamp(round(est.d / 0.005) * 0.005, 0.0, 0.5)
        radial = est.radial and target > 0
        if abs(est.d - self.value) <= 0.005 and radial == self.radial:   # close enough: keep
            if (self.value, self.radial) != self.saved and now - self.last_save >= 10.0:
                self.save(now)
            return None
        self.value, self.radial, self.source = target, radial, "measured"
        if now - self.last_save >= 10.0:
            self.save(now)
        return "Deadzone compensation set to %.3f (VRChat deadzone %s)." % (
            self.value, describe_estimate(est))

    def key(self, ch, now):
        """Handle a hotkey; returns a message to print, or None if the key is not ours."""
        if ch in "[]":
            step = COMP_STEP if ch == "]" else -COMP_STEP
            self.value = clamp(round((self.value + step) / 0.005) * 0.005, 0.0, 0.5)
        elif ch == "0":
            self.value, self.radial = 0.0, False
        elif ch in "sS":
            return ("Saved deadzone compensation %.3f to the config." % self.value
                    if self.save(now) else "Could not save the config file.")
        elif ch in "aA":
            self.auto = not self.auto
            return "Auto deadzone %s." % ("on" if self.auto else "off (keeps the current value)")
        else:
            return None
        self.auto, self.source = False, "manual"
        return ("Deadzone compensation %.3f (manual; auto paused - press A to resume, "
                "S to save)." % self.value)

    def save(self, now):
        """Write the current value to the config file."""
        self.last_save = now
        if self.path is None:
            return False
        ok = save_settings_to_file(self.path, {"osc_deadzone_compensation": round(self.value, 4),
                                               "osc_deadzone_radial": self.radial})
        if ok:
            self.saved = (self.value, self.radial)
        return ok

    def finish(self, now):
        """At exit: keep a measured value that was not saved yet."""
        if self.source == "measured" and (self.value, self.radial) != self.saved:
            self.save(now)

    def status(self, est):
        """Status-line fragment."""
        mode = "auto" if self.auto else "manual" if self.source == "manual" else "fixed"
        text = "DZ %.3f%s %s" % (self.value, "r" if self.radial else "", mode)
        if est is not None and (est.d is not None or est.points):
            text += " [VRC %s]" % describe_estimate(est)
        return text


# ----------------------------------------------------------------------------
# Force feedback (SDL2 haptics through pysdl2; optional)
# ----------------------------------------------------------------------------

FFB_TIMEOUT_S = 0.25         # no [LSFFB] 1 line for this long -> fade out
FFB_FADE_PER_S = 12.0        # fade speed: full scale in 1/12 s, so always below 0.1 s
FFB_SLEW_PER_S = 8.0         # normal torque slew-rate limit (full scale per second)
FFB_RUMBLE_SLEW_PER_S = 20.0
FFB_ENGINE_SLEW_PER_S = 4.0  # engine vibration level changes smoothly (it follows the throttle)
FFB_LOCK_SLEW_PER_S = 15.0   # lock-up vibration comes in quickly
ENGINE_FLOOR = 0.09           # a wheelbase ignores tiny vibrations: from ENGINE_FLOOR_RAMP up the buzz starts here
ENGINE_FLOOR_RAMP = 0.10      # below this setting the floor fades in, so 1 % is only a faint buzz
ENGINE_PERIOD_STEP = 0.08     # change the engine sine's period only when it moves 8 % (or after a while):
ENGINE_PERIOD_HOLD_S = 0.25   # each period change restarts the effect, which weakens the buzz if done often
ENGINE_HZ_RANGE = (8.0, 120.0)  # engine vibration frequency = ffb_engine_hz x rpm / redline (60 Hz: 11 Hz at idle)
ENGINE_LIMITER_HZ = 9.0      # on the rev limiter the engine vibration stutters at this rate
LOCK_HZ = 40.0               # brake lock-up buzz (lower than the usual kerb rumble)
SHIFT_KICK_S = 0.12          # gear shift kick: a short burst on the lock-up buzz (40 Hz) that fades to half,
                             # never a push on the rim
FFB_LOWPASS_S = 0.02         # light low-pass on the world's 30 Hz torque steps
FFB_TEST_LEVEL = 0.15        # --ffb-test strength (fraction of the device maximum)
FFB_INSTALL_HINT = ("To install it, start 'Start LegendaryCard Bridge.bat' while online (if an earlier "
                    "attempt failed, delete .venv\\ffb_install_failed.txt first).")
HAPTIC_FEATURES = ("CONSTANT", "SINE", "LEFTRIGHT", "TRIANGLE", "SAWTOOTHUP", "SAWTOOTHDOWN",
                   "RAMP", "SPRING", "DAMPER", "INERTIA", "FRICTION", "CUSTOM", "GAIN",
                   "AUTOCENTER", "STATUS", "PAUSE")


class FfbError(Exception):
    """The force feedback device cannot be used (right now)."""


class FfbUnavailable(FfbError):
    """Force feedback cannot work at all here (library missing)."""


def load_sdl2():
    """Import pysdl2 (with its bundled SDL2.dll) or raise FfbUnavailable."""
    import warnings
    own = os.path.join(getattr(sys, "_MEIPASS", ""), "sdl2dll", "dll")
    if getattr(sys, "frozen", False) and os.path.isdir(own):
        # started by the Restart button of 1.6.0 / 1.6.1, the app got the old program's folder, which is gone: no SDL,
        # so no force feedback and no buttons above 32 (rotary knobs)
        os.environ["PYSDL2_DLL_PATH"] = own
    try:
        with warnings.catch_warnings():   # pysdl2 warns which SDL2.dll it uses - fine
            warnings.simplefilter("ignore")
            import sdl2   # noqa: imported late on purpose - the bridge works without it
    except Exception as exc:  # ImportError, or RuntimeError when SDL2.dll is missing
        raise FfbUnavailable("pysdl2 / pysdl2-dll not installed (%s)" % exc) from None
    return sdl2


def choose_haptic(names, wanted="", hint=None):
    """Index of the haptic device to use from a list of names, or None.

    wanted (ffb_device_name) wins and has no fallback; then the calibrated steering device's
    name; then anything called MOZA. Other devices (gamepads...) are never picked by accident.
    """
    lowered = [name.lower() for name in names]
    if wanted:
        return next((i for i, name in enumerate(lowered) if wanted.lower() in name), None)
    hint_name = (hint or {}).get("name", "").lower()
    if hint_name:
        for i, name in enumerate(lowered):
            if name == hint_name:
                return i
        for i, name in enumerate(lowered):
            if name and (name in hint_name or hint_name in name):
                return i
    return next((i for i, name in enumerate(lowered) if "moza" in name), None)


WHEEL_WORDS = ("wheel", "driving force", "g29", "g920", "g923", "g27", "g25", "logitech", "thrustmaster",
               "fanatec", "simagic", "simucube", "cammus", "asetek", "moza")


def only_wheel(names):
    """Index of the one force feedback device that is called like a racing wheel; None if there are none or several."""
    found = [i for i, name in enumerate(names) if any(word in name.lower() for word in WHEEL_WORDS)]
    return found[0] if len(found) == 1 else None


def no_device_text(names, failed, hint=None):
    """Why no force feedback device was opened, and what the user can do about it."""
    logitech = (hint or {}).get("vid") == LOGITECH_VENDOR_ID
    if not names:
        text = "Windows reports no force feedback wheel at all"
        if logitech:
            text += (": install and start Logitech G HUB, set the switch on a G29 to PC (no PC position: try PS4, then PS3), re-plug the wheel, then "
                     "press Test")
        elif hint:
            text += ": check the wheel is switched on and its driver software is installed, then press Test"
    elif failed:
        text = "found the wheel but could not open it: close other racing games, then press Test"
    elif not hint:
        text = "set your steering on the Controls tab first"
    else:
        text = "no force feedback device matches %s" % hint.get("name", "the steering wheel")
    return "%s (SDL sees: %s)%s" % (text, ", ".join(names) or "none", "; " + "; ".join(failed) if failed else "")


# Ways to ask for an effect, tried in this order until the wheel's driver takes one: (steering axis only, finite).
# The first is what the bridge always used (Moza). A Logitech G29 refused it (2026-12-06, "Unable to create effect"):
# SDL turns "infinite" into microseconds in 32 bits, which overflows to a senseless duration, and it addresses every
# axis the driver lists. A finite effect is started again before it runs out.
EFFECT_SHAPES = ((False, False), (False, True), (True, True), (True, False))
FINITE_EFFECT_MS = 30000
DI_ERRORS = {0x80070057: "invalid parameter", 0x80040201: "device full", 0x80040205: "not exclusively acquired",
             0x80040206: "incomplete effect", 0x80040202: "device has more data", 0x8007000C: "not acquired",
             0x80070005: "another program has the wheel", 0x80004001: "not supported", 0x80004005: "general failure",
             0x80040154: "driver not registered", 0x80040203: "effect not downloaded", 0x80040209: "unplugged"}


class DIEFFECT(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in ("dwSize", "dwFlags", "dwDuration", "dwSamplePeriod", "dwGain",
                                               "dwTriggerButton", "dwTriggerRepeatInterval", "cAxes")] + [
        ("rgdwAxes", ctypes.c_void_p), ("rglDirection", ctypes.c_void_p), ("lpEnvelope", ctypes.c_void_p),
        ("cbTypeSpecificParams", ctypes.c_uint32), ("lpvTypeSpecificParams", ctypes.c_void_p),
        ("dwStartDelay", ctypes.c_uint32)]


def di_create_code(device):
    """Ask a DirectInput device (IDirectInputDevice8 pointer) for a plain one-axis constant force, as Microsoft's
    sample does, and return the HRESULT. The effect is never started and is released again."""
    axis, direction, level = ctypes.c_uint32(0), ctypes.c_int32(0), ctypes.c_int32(0)
    e = DIEFFECT(dwFlags=0x12, dwDuration=0xFFFFFFFF, dwGain=10000, dwTriggerButton=0xFFFFFFFF, cAxes=1)
    e.dwSize = ctypes.sizeof(DIEFFECT)
    e.rgdwAxes, e.rglDirection = ctypes.addressof(axis), ctypes.addressof(direction)
    e.cbTypeSpecificParams, e.lpvTypeSpecificParams = 4, ctypes.addressof(level)
    guid = (ctypes.c_ubyte * 16)(*bytes.fromhex("201C5413338ED0119AD000A0C9A06E35"))     # GUID_ConstantForce
    out = ctypes.c_void_p()
    method = lambda obj, i: ctypes.cast(ctypes.c_void_p.from_address(obj).value, ctypes.POINTER(ctypes.c_void_p))[i]
    create = ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_void_p)(method(device, 18))
    code = create(device, ctypes.addressof(guid), ctypes.addressof(e), ctypes.addressof(out), None)
    if code < 0x80000000 and out.value:
        ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(method(out.value, 2))(out.value)
    return code


def refusal_details(sdl2, haptic):
    """Why the driver refuses effects, for the message: SDL drops Windows' error code, so ask DirectInput directly.
    Reads SDL 2.32's private structs, and only when they agree with what SDL itself reports."""
    try:
        text = "axes %d" % sdl2.SDL_HapticNumAxes(haptic)
        version = sdl2.SDL_version()
        sdl2.SDL_GetVersion(ctypes.byref(version))
        base = ctypes.cast(haptic, ctypes.c_void_p).value
        u32 = lambda at: ctypes.c_uint32.from_address(at).value
        if (version.major, version.minor) != (2, 32) or ctypes.sizeof(ctypes.c_void_p) != 8 \
                or u32(base + 16) != 128 or u32(base + 24) != sdl2.SDL_HapticQuery(haptic) \
                or u32(base + 28) != sdl2.SDL_HapticNumAxes(haptic):
            return text
        device = ctypes.c_void_p.from_address(ctypes.c_void_p.from_address(base + 32).value).value
        code = di_create_code(device)
        return "%s, Windows code 0x%08X%s" % (text, code, " = " + DI_ERRORS[code] if code in DI_ERRORS else "")
    except Exception as exc:
        return "no details: %s" % exc


class SdlHaptic:
    """One force feedback device through SDL2: a constant force plus sines for rumble, engine and
    brake lock-up.

    set_levels(force, rumble, engine, engine_hz, lock): force -1..1 (+ = rim pulled clockwise),
    rumble, engine and lock 0..1, all as a fraction of the device maximum. The engine sine's
    frequency follows the revs. If the device cannot hold the engine or lock-up effect, the engine
    vibration is skipped and the lock-up is played on the rumble effect instead. Effects are created at level 0 and only started when a
    non-zero level is first asked for.
    """

    def __init__(self, settings, hint=None):
        """Open the matching device (raises FfbUnavailable / FfbError)."""
        self.sdl = sdl2 = load_sdl2()
        self.lock = threading.Lock()
        self.haptic = None
        self.joystick = None
        self.effects = {}       # "force"/"rumble"/"engine"/"lock" -> effect id
        self.running = set()
        self.started = {}       # effect id -> when it was last started (finite effects are started again)
        self.shapes = {}        # kind -> the EFFECT_SHAPES entry the driver accepted
        self.sent = {}
        self.rumble_ms = int(round(1000.0 / settings.get("ffb_rumble_hz", 30.0)))
        self.engine_ms = 40
        self.engine_ms_at = 0.0
        sdl2.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
        if sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_HAPTIC) != 0:
            raise FfbError("SDL could not start: %s" % self._error())
        self.subsystems = sdl2.SDL_INIT_HAPTIC
        try:
            self._open(settings.get("ffb_device_name", ""), hint)
            self.caps = sdl2.SDL_HapticQuery(self.haptic)
            self.axes = sdl2.SDL_HapticNumAxes(self.haptic)
            self.max_effects = sdl2.SDL_HapticNumEffects(self.haptic)
            if not self.caps & sdl2.SDL_HAPTIC_CONSTANT:
                raise FfbError("%s has no constant-force effect" % self.name)
            self.effects["force"] = self._new_effect("force")
            if self.caps & sdl2.SDL_HAPTIC_SINE:
                for extra in ("rumble", "lock", "engine"):         # optional: a device may hold fewer effects
                    try:
                        self.effects[extra] = self._new_effect(extra)
                    except FfbError:
                        break
            if self.caps & sdl2.SDL_HAPTIC_FRICTION:
                try:
                    self.effects["friction"] = self._new_effect("friction")
                except FfbError:
                    pass                    # then the app makes a gentler drag itself (TyreFeel)
            self.can_friction = "friction" in self.effects
        except Exception:
            self.close()
            raise

    def _error(self):
        """SDL's last error message."""
        return (self.sdl.SDL_GetError() or b"").decode("utf-8", "replace")

    @staticmethod
    def device_names(sdl2):
        """Names of all haptic devices SDL sees."""
        return [(sdl2.SDL_HapticName(i) or b"").decode("utf-8", "replace")
                for i in range(sdl2.SDL_NumHaptics())]

    def _open(self, wanted, hint):
        """Open the haptic device to use (see choose_haptic), falling back to USB IDs."""
        sdl2 = self.sdl
        names = self.device_names(sdl2)
        index = choose_haptic(names, wanted, hint)
        failed = []              # SDL's reasons, for the message when nothing opens
        if index is not None:
            self.haptic = sdl2.SDL_HapticOpen(index)
            self.name = names[index]
            if not self.haptic:
                failed.append("%s: %s" % (names[index], self._error() or "could not open"))
        if not self.haptic and not wanted and sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_JOYSTICK) == 0:
            # Same wheel, but the haptic name differs, or opening it by name failed (2026-12-05: two Logitech G29
            # testers got no force feedback): open it through its joystick, matched by USB vendor/product.
            self.subsystems |= sdl2.SDL_INIT_JOYSTICK
            ids = {(MOZA_VENDOR_ID, None)}
            if hint:
                ids.add((hint.get("vid"), hint.get("pid")))
            for i in range(sdl2.SDL_NumJoysticks()):
                vid = sdl2.SDL_JoystickGetDeviceVendor(i)
                pid = sdl2.SDL_JoystickGetDeviceProduct(i)
                if (vid, pid) not in ids and (vid, None) not in ids:
                    continue
                joystick = sdl2.SDL_JoystickOpen(i)
                if joystick and sdl2.SDL_JoystickIsHaptic(joystick) == 1:
                    self.haptic = sdl2.SDL_HapticOpenFromJoystick(joystick)
                    if self.haptic:
                        self.joystick = joystick
                        self.name = (sdl2.SDL_JoystickName(joystick) or b"?").decode(
                            "utf-8", "replace")
                        break
                    failed.append("joystick %04X:%04X: %s" % (vid or 0, pid or 0, self._error() or "could not open"))
                if joystick:
                    sdl2.SDL_JoystickClose(joystick)
        if not self.haptic and not wanted and index is None:
            index = only_wheel(names)            # last resort: the only racing wheel there is
            if index is not None:
                self.haptic = sdl2.SDL_HapticOpen(index)
                self.name = names[index]
                if not self.haptic:
                    failed.append("%s: %s" % (names[index], self._error() or "could not open"))
        if not self.haptic:
            raise FfbError(no_device_text(names, failed, hint))

    def _effect(self, kind, value, shape=None):
        """An SDL_HapticEffect for the force (constant) or a rumble / engine / lock sine at value."""
        sdl2 = self.sdl
        steering_axis, finite = shape or self.shapes.get(kind, EFFECT_SHAPES[0])
        if steering_axis and kind == "force":
            value = -value          # on the steering axis a positive level comes from the right
        effect = sdl2.SDL_HapticEffect()
        if kind == "friction":          # the wheelbase resists turning by itself: no delay, never pushes
            effect.type = sdl2.SDL_HAPTIC_FRICTION
            part = effect.condition
            for axis in range(3):
                part.right_sat[axis] = part.left_sat[axis] = 0xFFFF
                part.right_coeff[axis] = part.left_coeff[axis] = value
            direction = 1
        elif kind == "force":
            effect.type = sdl2.SDL_HAPTIC_CONSTANT
            part = effect.constant
            part.level = value
            # SDL directions say where the force comes FROM: from the left (-1) = pushes the
            # rim to the right, i.e. clockwise for a positive level.
            direction = -1
        else:
            effect.type = sdl2.SDL_HAPTIC_SINE
            part = effect.periodic
            part.period = {"engine": self.engine_ms, "lock": int(round(1000.0 / LOCK_HZ))}.get(
                kind, self.rumble_ms)
            part.magnitude = value
            direction = 1
        part.type = effect.type
        if steering_axis:
            part.direction.type = sdl2.SDL_HAPTIC_STEERING_AXIS
        else:
            part.direction.type = sdl2.SDL_HAPTIC_CARTESIAN
            part.direction.dir[0] = direction
        part.length = FINITE_EFFECT_MS if finite else sdl2.SDL_HAPTIC_INFINITY
        return effect

    def _new_effect(self, kind):
        """Create (but do not start) an effect at level 0, in the first shape the driver accepts."""
        known = self.shapes.get("force")
        for shape in ([known] if known else []) + [x for x in EFFECT_SHAPES if x != known]:
            effect_id = self.sdl.SDL_HapticNewEffect(self.haptic, ctypes.byref(self._effect(kind, 0, shape)))
            if effect_id >= 0:
                self.shapes[kind] = shape
                self.sent[kind] = 0
                return effect_id
        error = self._error()
        raise FfbError("%s refuses the %s effect: %s (%s)" % (
            self.name, kind, error, refusal_details(self.sdl, self.haptic) if kind == "force" else "optional"))

    def _run(self, kind, now):
        """Start an effect that is not playing yet, or a finite one again before it runs out."""
        effect_id = self.effects[kind]
        if effect_id in self.running and not (
                self.shapes.get(kind, EFFECT_SHAPES[0])[1]
                and now - self.started.get(effect_id, now) > FINITE_EFFECT_MS / 2000.0):
            return
        if self.sdl.SDL_HapticRunEffect(self.haptic, effect_id, 1) != 0:
            raise FfbError("cannot start the effect: %s" % self._error())
        self.running.add(effect_id)
        self.started[effect_id] = now

    def _update(self, kind, value, threshold):
        """Send a new level for one effect if it changed enough; start it on first use."""
        effect_id = self.effects.get(kind)
        last = self.sent.get(kind, 0)
        if effect_id is None:
            return
        if value == last or (value and abs(value - last) < threshold):
            if last:
                self._run(kind, time.perf_counter())
            return
        effect = self._effect(kind, value)
        if self.sdl.SDL_HapticUpdateEffect(self.haptic, effect_id, ctypes.byref(effect)) != 0:
            raise FfbError("update failed: %s" % self._error())
        self.sent[kind] = value
        if value:
            self._run(kind, time.perf_counter())

    def set_friction(self, level):
        """How hard the wheelbase itself resists turning, 0..1 (see can_friction)."""
        with self.lock:
            if self.haptic is not None and "friction" in self.effects:
                self._update("friction", int(round(clamp(level, 0.0, 1.0) * 32767)), 60)

    def set_levels(self, force, rumble, engine=0.0, engine_hz=None, lock=0.0):
        """Set the constant force (-1..1), the rumble / engine / lock-up amplitudes (0..1) and
        the engine frequency (Hz)."""
        with self.lock:
            if self.haptic is None:
                raise FfbError("device closed")
            if "lock" not in self.effects:
                rumble = max(rumble, lock)
            self._update("force", int(round(clamp(force, -1.0, 1.0) * 32767)), 30)
            self._update("rumble", int(round(clamp(rumble, 0.0, 1.0) * 32767)), 300)
            self._update("lock", int(round(clamp(lock, 0.0, 1.0) * 32767)), 300)
            if "engine" in self.effects:
                if engine_hz:
                    ms = int(round(1000.0 / clamp(engine_hz, *ENGINE_HZ_RANGE)))
                    now = time.perf_counter()
                    big = abs(ms - self.engine_ms) >= max(1.0, ENGINE_PERIOD_STEP * self.engine_ms)
                    if ms != self.engine_ms and (big or now - self.engine_ms_at >= ENGINE_PERIOD_HOLD_S):
                        self.engine_ms, self.engine_ms_at = ms, now
                        if self.sent.get("engine"):
                            self.sent["engine"] = -1     # resend with the new period
                self._update("engine", int(round(clamp(engine, 0.0, 1.0) * 32767)), 200)

    def info(self):
        """Capabilities as a dict (for --ffb-info and the report)."""
        sdl2 = self.sdl
        effects = [name.lower() for name in HAPTIC_FEATURES
                   if self.caps & getattr(sdl2, "SDL_HAPTIC_" + name, 0)]
        return {"name": self.name, "axes": self.axes, "max_effects": self.max_effects,
                "features": effects, "effects_created": sorted(self.effects), "shapes": dict(self.shapes)}

    def close(self):
        """Stop and destroy the effects, close the device and SDL. Safe to call repeatedly."""
        with self.lock:
            sdl2 = self.sdl
            if self.haptic:
                if self.running:
                    sdl2.SDL_HapticStopAll(self.haptic)
                for effect_id in self.effects.values():
                    sdl2.SDL_HapticDestroyEffect(self.haptic, effect_id)
                sdl2.SDL_HapticClose(self.haptic)
            if self.joystick:
                sdl2.SDL_JoystickClose(self.joystick)
            if self.subsystems:
                sdl2.SDL_QuitSubSystem(self.subsystems)
            self.haptic = self.joystick = None
            self.subsystems = 0
            self.effects, self.running = {}, set()


# ---- Logitech G29 without Windows' force feedback driver -------------------------------------------------------------
# 2026-12-13: a G29 whose Windows entry names no force motor ("axes 0"): DirectInput refuses every effect on that PC, while
# the same app works on another. The wheel also takes plain 7-byte commands over USB (the ones the Linux driver hid-lg4ff
# sends), so when Windows refuses, the bridge talks to the wheel itself. Never used while the normal way works.

G29_PID = 0xC24F                       # the G29 with its switch at PS3
LOGI_NEUTRAL = 0x80                    # force byte: below 0x80 turns the rim right, above it left
LOGI_STOP = bytes((0x13, 0, 0, 0, 0, 0, 0))
LOGI_NO_SPRING = bytes((0xF5, 0, 0, 0, 0, 0, 0))
LOGI_STEP_S = 0.004                    # the vibrations are mixed in here, so this has to be well above their frequency
LOGI_QUIET_S = 0.3                     # no new levels for this long: let the rim go


def logi_force(level):
    """The command for a constant force, -1..1 (+ = clockwise)."""
    byte = int(clamp(LOGI_NEUTRAL - round(clamp(level, -1.0, 1.0) * 127), 0, 255))
    return LOGI_STOP if byte == LOGI_NEUTRAL else bytes((0x11, 0x08, byte, 0x80, 0, 0, 0))


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", ctypes.c_ushort), ("UsagePage", ctypes.c_ushort), ("InputLength", ctypes.c_ushort),
                ("OutputLength", ctypes.c_ushort), ("FeatureLength", ctypes.c_ushort), ("rest", ctypes.c_ushort * 27)]


def hid_paths(vid, pid):
    """Windows' device paths of the HID devices with these USB ids (raw input list; opens nothing)."""
    class Entry(ctypes.Structure):
        _fields_ = [("handle", ctypes.c_void_p), ("kind", ctypes.c_uint32)]
    user32 = ctypes.WinDLL("user32")
    info = user32.GetRawInputDeviceInfoW
    info.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint))
    count = ctypes.c_uint(0)
    size = ctypes.sizeof(Entry)
    user32.GetRawInputDeviceList(None, ctypes.byref(count), size)
    if not count.value:
        return []
    entries = (Entry * (count.value + 8))()
    count.value += 8
    found = ctypes.c_int(user32.GetRawInputDeviceList(entries, ctypes.byref(count), size)).value
    paths, tag = [], "VID_%04X&PID_%04X" % (vid, pid)
    for entry in entries[:max(found, 0)]:
        length = ctypes.c_uint(0)
        info(entry.handle, 0x20000007, None, ctypes.byref(length))
        name = ctypes.create_unicode_buffer(length.value + 1)
        if info(entry.handle, 0x20000007, name, ctypes.byref(length)) not in (0, 0xFFFFFFFF) and tag in name.value.upper():
            paths.append(name.value)
    return paths


class HidWriter:
    """A HID device opened for sending commands (7 bytes, padded to what the device expects)."""

    def __init__(self, path):
        """Raises FfbError when it is not a joystick that takes commands, or cannot be opened."""
        self.k32 = k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                    ctypes.c_uint32, ctypes.c_void_p)
        k32.WriteFile.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                  ctypes.c_void_p)
        k32.CloseHandle.argtypes = (ctypes.c_void_p,)
        self.handle = k32.CreateFileW(path, 0xC0000000, 3, None, 3, 0, None)      # read + write, shared with everybody
        if self.handle in (None, ctypes.c_void_p(-1).value):
            self.handle = None
            raise FfbError("Windows does not let the bridge open it (error %d)" % ctypes.get_last_error())
        try:
            self.caps = self._caps()
            if self.caps.UsagePage != 1 or self.caps.Usage not in (4, 5) or self.caps.OutputLength < 8:
                raise FfbError("not the part of the wheel that takes forces")
        except Exception:
            self.close()
            raise

    def _caps(self):
        hid = ctypes.WinDLL("hid")
        data, caps = ctypes.c_void_p(), HIDP_CAPS()
        hid.HidD_GetPreparsedData.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        hid.HidD_FreePreparsedData.argtypes = (ctypes.c_void_p,)
        hid.HidP_GetCaps.argtypes = (ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS))
        if not hid.HidD_GetPreparsedData(self.handle, ctypes.byref(data)):
            raise FfbError("Windows does not describe it")
        hid.HidP_GetCaps(data, ctypes.byref(caps))
        hid.HidD_FreePreparsedData(data)
        return caps

    def write(self, command):
        """Send one command (raises FfbError when the wheel is gone)."""
        data = (b"\0" + command).ljust(self.caps.OutputLength, b"\0")
        done = ctypes.c_uint32(0)
        if self.handle is None or not self.k32.WriteFile(self.handle, data, len(data), ctypes.byref(done), None):
            raise FfbError("the wheel does not take commands (error %d)" % ctypes.get_last_error())

    def close(self):
        """Release the device."""
        if self.handle is not None:
            self.k32.CloseHandle(self.handle)
            self.handle = None


class LogitechDirect:
    """A G29 driven with its own USB commands. Same use as SdlHaptic; the vibrations are mixed into the force here."""

    def __init__(self, settings, writer, clock=time.perf_counter, thread=True):
        """writer: HidWriter (or a stand-in for --selftest)."""
        self.name = "G29 Driving Force Racing Wheel (direct USB)"
        self.rumble_ms = int(round(1000.0 / settings.get("ffb_rumble_hz", 30.0)))
        self.writer, self.clock = writer, clock
        self.lock = threading.Lock()
        self.levels = (0.0, 0.0, 0.0, 0.0)          # force, rumble, engine, lock
        self.engine_hz = 40.0
        self.set_at = self.last = clock()
        self.phase = [0.0, 0.0, 0.0]                # so a new frequency does not make the vibration jump
        self.sent = None
        self.error = None
        self.closing = threading.Event()
        writer.write(LOGI_STOP)
        writer.write(LOGI_NO_SPRING)                # its own centring spring would fight the car's steering
        self.thread = threading.Thread(target=self._loop, daemon=True) if thread else None
        if self.thread:
            self.thread.start()

    def _loop(self):
        while not self.closing.wait(LOGI_STEP_S):
            try:
                self.step()
            except Exception as exc:
                self.error = str(exc)
                return

    def step(self):
        """Work out the force of this moment and send it if it changed."""
        with self.lock:
            now = self.clock()
            dt, self.last = clamp(now - self.last, 0.0, 0.05), now
            force, rumble, engine, lock = self.levels if now - self.set_at <= LOGI_QUIET_S else (0.0,) * 4
            hz = (1000.0 / max(self.rumble_ms, 1), self.engine_hz, LOCK_HZ)
            for i, level in enumerate((rumble, engine, lock)):
                self.phase[i] = (self.phase[i] + hz[i] * dt) % 1.0
                force += level * math.sin(2.0 * math.pi * self.phase[i])
            command = logi_force(force)
            if command != self.sent:
                self.writer.write(command)
                self.sent = command

    def set_levels(self, force, rumble, engine=0.0, engine_hz=None, lock=0.0):
        """Like SdlHaptic.set_levels."""
        if self.error or self.closing.is_set():
            raise FfbError(self.error or "device closed")
        with self.lock:
            self.levels = (clamp(force, -1.0, 1.0), clamp(rumble, 0.0, 1.0), clamp(engine, 0.0, 1.0), clamp(lock, 0.0, 1.0))
            if engine_hz:
                self.engine_hz = clamp(engine_hz, *ENGINE_HZ_RANGE)
            self.set_at = self.clock()

    def info(self):
        """Capabilities as a dict (for --ffb-info)."""
        return {"name": self.name, "axes": 1, "max_effects": 4, "features": ["constant", "sine (mixed)"],
                "effects_created": ["engine", "force", "lock", "rumble"]}

    def close(self):
        """Let the rim go and release the wheel. Safe to call repeatedly."""
        self.closing.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(0.5)
        with self.lock:
            try:
                self.writer.write(LOGI_STOP)
            except Exception:
                pass
            self.writer.close()


def motor_entry(vid, pid):
    """What Windows' list of controllers says about this wheel's force motor, for the message. Only reads."""
    try:
        import winreg
        key = r"SYSTEM\CurrentControlSet\Control\MediaProperties\PrivateProperties\Joystick\OEM\VID_%04X&PID_%04X" % (vid, pid)
        found = []
        for root, label in ((winreg.HKEY_CURRENT_USER, "user"), (winreg.HKEY_LOCAL_MACHINE, "PC")):
            try:
                winreg.CloseKey(winreg.OpenKey(root, key))
            except OSError:
                found.append("%s: no entry" % label)
                continue
            try:
                with winreg.OpenKey(root, key + r"\Axes\0") as axis:
                    motor = bytes(winreg.QueryValueEx(axis, "Attributes")[0])[0] & 1
            except (OSError, IndexError, TypeError):
                motor = 0
            found.append("%s: %s" % (label, "motor" if motor else "no motor"))
        return ", ".join(found)
    except Exception as exc:
        return "unreadable: %s" % exc


def open_haptic(settings, hint=None, normal=SdlHaptic, paths=hid_paths, writer=HidWriter):
    """Open the force feedback device: through Windows as always; a G29 that Windows refuses directly over USB."""
    try:
        return normal(settings, hint)
    except FfbError as exc:
        ids = ((hint or {}).get("vid"), (hint or {}).get("pid"))
        if ids != (LOGITECH_VENDOR_ID, G29_PID) or settings.get("ffb_device_name", ""):
            raise
        why = "no USB path"
        for path in paths(*ids):
            try:
                return LogitechDirect(settings, writer(path))
            except FfbError as direct:
                why = str(direct)
        raise FfbError("%s. Direct: %s. Driver entry - %s. Reinstall Logitech G HUB, then re-plug the wheel" % (
            exc, why, motor_entry(*ids))) from None


class FakeWheelSdl:
    """SDL stand-in for --selftest: accepts(direction type, length) says which effects the 'driver' takes."""

    def __init__(self, accepts):
        self.accepts, self.runs, self.force, self.real = accepts, [], None, load_sdl2()

    def __getattr__(self, name):
        return getattr(self.real, name)

    def _part(self, ref):
        effect = ref._obj
        return effect.constant if effect.type == self.real.SDL_HAPTIC_CONSTANT else effect.periodic

    def SDL_HapticNewEffect(self, _haptic, ref):
        part = self._part(ref)
        self.next_id = getattr(self, "next_id", -1) + 1
        return self.next_id if self.accepts(part.direction.type, part.length) else -1

    def SDL_HapticUpdateEffect(self, _haptic, _id, ref):
        part = self._part(ref)
        if ref._obj.type == self.real.SDL_HAPTIC_CONSTANT:
            self.force = (part.direction.type, part.level, part.direction.dir[0])
        return 0

    def SDL_HapticRunEffect(self, _haptic, effect_id, _iterations):
        self.runs.append(effect_id)
        return 0

    def SDL_HapticNumAxes(self, _haptic):
        raise RuntimeError("fake")

    def SDL_GetError(self):
        return b"Haptic error Unable to create effect"


class RecordingHaptic:
    """Stand-in haptic device that only records what it is told (tests, --selftest)."""

    def __init__(self, settings=None, hint=None, clock=time.perf_counter):
        """Open nothing."""
        self.name = "recording stub"
        self.clock = clock
        self.log = []          # (time, force, rumble)
        self.extra_log = []    # (time, engine, engine_hz, lock)
        self.closed = False
        self.can_friction = True
        self.friction_log = []  # (time, friction)

    def set_friction(self, level):
        """Record the wheelbase friction."""
        if not self.friction_log or self.friction_log[-1][1] != level:
            self.friction_log.append((self.clock(), level))

    def set_levels(self, force, rumble, engine=0.0, engine_hz=None, lock=0.0):
        """Record a level change."""
        if self.closed:
            raise FfbError("device closed")
        if not self.log or self.log[-1][1:] != (force, rumble):
            self.log.append((self.clock(), force, rumble))
        if not self.extra_log or self.extra_log[-1][1:] != (engine, engine_hz, lock):
            self.extra_log.append((self.clock(), engine, engine_hz, lock))

    def info(self):
        """Pretend capabilities."""
        return {"name": self.name, "axes": 1, "max_effects": 2,
                "features": ["constant", "sine"], "effects_created": ["engine", "force", "lock", "rumble"]}

    def close(self):
        """Mark closed."""
        self.closed = True


def approach(value, target, step):
    """Move value towards target by at most step."""
    if value < target:
        return min(target, value + step)
    return max(target, value - step)


def engine_vibration(sample, gain, hz_at_redline=60.0):
    """(amplitude 0..1, frequency Hz or None) of the engine vibration for one [LSFFB] sample.

    The frequency follows the revs: hz_at_redline at the redline, proportionally less below. The amplitude is gain at full
    throttle at the redline and about half of it idling off the throttle, on top of ENGINE_FLOOR
    (a wheelbase ignores small, fast vibrations), which fades in over settings 0..ENGINE_FLOOR_RAMP so
    the lowest settings stay faint. rpm 0 (an older
    world without the engine fields) or gain 0 = no vibration.
    """
    if gain <= 0.0 or sample.rpm <= 0.0:
        return 0.0, None
    redline = sample.redline if sample.redline > 0.0 else 8600.0
    hz = clamp(hz_at_redline * sample.rpm / redline, *ENGINE_HZ_RANGE)
    load = 0.6 + 0.4 * sample.throttle
    revs = clamp(sample.rpm / sample.redline, 0.0, 1.0) if sample.redline > 0.0 else 0.5
    base = clamp(gain * load * (0.8 + 0.2 * revs), 0.0, 1.0)
    floor = ENGINE_FLOOR * clamp(gain / ENGINE_FLOOR_RAMP, 0.0, 1.0)
    return floor + (1.0 - floor) * base, hz


# ---- tyre weight and road grain (2026-12-14; ideas with Gemini) --------------------------------------------------------
# The world reaches us ~23 times a second, too slow for grain, so this part is made here from the car's speed, the surface
# and the real rim angle. Strong friction or springs made here would shake the rim because of the delay: the heavy part is
# the wheelbase's own friction effect, and what the app adds is soft. Numbers are shares of full force at slider 50 %.
FEEL_HZ = 240.0              # how often the feel is worked out while driving
FEEL_STALE_S = 0.1           # no rim reading for this long: no feel
FEEL_FRICTION = 0.20         # parked: the wheelbase's own friction
FEEL_DRAG = 0.16             # parked, wheelbase without a friction effect: drag made by the app...
FEEL_DRAG_DEG_S = 60.0       # ...reached softly at this rim speed, or it would shake
FEEL_TWIST = 0.06            # the tread twists before it scrubs, and springs back
FEEL_TWIST_DEG = 14.0
FEEL_RELAX_M = 0.5           # rolling this far undoes the twist
FEEL_FADE_MS = 5.0           # parked weight is gone at this speed (18 km/h)
FEEL_GRIT = 0.04             # rubber scrubbing over the stones while the rim turns
FEEL_GRIT_DEG = 1.3
FEEL_GRAIN = 0.04            # the asphalt while rolling
FEEL_STONE_M = 0.25
FEEL_GRAIN_MAX_HZ = 45.0
FEEL_MAX_SLOPE = 0.20        # steepest drag / twist the delay allows (see FEEL_DRAG), as a share of the device's force


def smooth_noise(x):
    """Smooth, uneven noise -1..1 that is always the same at the same x."""
    i = math.floor(x)
    u = x - i
    u = u * u * (3.0 - 2.0 * u)

    def at(n):
        return (math.sin(n * 127.1 + 311.7) * 43758.5453) % 1.0 * 2.0 - 1.0
    return at(i) * (1.0 - u) + at(i + 1) * u


class TyreFeel:
    """The weight of the front tyres (parked, crawling) and the grain of the road (turning, rolling)."""

    def __init__(self):
        self.angle = None
        self.reset()

    def reset(self):
        """Forget the twist (not driving)."""
        self.angle, self.speed, self.twist, self.turned, self.rolled, self.asphalt = None, 0.0, 0.0, 0.0, 0.0, 0.0

    def step(self, angle, v, surface, steering, weight, grain, gain, can_friction, dt):
        """(force, friction) for this moment, shares of the device's full force; force + = rim pushed clockwise.

        angle: rim in degrees (+ = right), v: car speed m/s, surface: 0 = asphalt, steering: the car's own force now,
        weight / grain: sliders 0..1 (0.5 = as designed), gain: the Strength slider.
        """
        if self.angle is None:
            self.angle = angle
        turned, self.angle = angle - self.angle, angle
        if dt <= 0.0:
            return 0.0, 0.0
        self.speed += (turned / dt - self.speed) * (1.0 - math.exp(-dt * 2.0 * math.pi * 25.0))
        w, weight, grain = self.speed, 2.0 * weight * gain, 2.0 * grain * gain
        fade = max(0.0, 1.0 - v / FEEL_FADE_MS)
        # weight: a soft twist of the tread, then friction
        span = FEEL_TWIST_DEG * max(1.0, weight * FEEL_TWIST / (FEEL_MAX_SLOPE * 0.24))
        self.twist = clamp((self.twist + turned) * math.exp(-v * dt / FEEL_RELAX_M), -span, span)
        force = -FEEL_TWIST * weight * fade * self.twist / span
        friction = FEEL_FRICTION * weight * fade if can_friction else 0.0
        if not can_friction:
            drag = FEEL_DRAG * weight
            force -= drag * fade * math.tanh(w / (FEEL_DRAG_DEG_S * max(1.0, drag / 0.128)))
        force -= clamp((0.0003 + 0.0004 * min(v / 45.0, 1.0)) * w * weight, -0.10, 0.10)      # thicker with speed
        # grain: tied to the rim angle when parked, to the distance when rolling, so nothing shakes while all is still
        self.turned += abs(turned)
        force -= FEEL_GRIT * grain * fade * math.tanh(w / 60.0) * smooth_noise(self.turned / FEEL_GRIT_DEG)
        self.asphalt = approach(self.asphalt, 1.0 if surface == 0 else 0.0, 4.0 * dt)
        self.rolled += min(v / FEEL_STONE_M, FEEL_GRAIN_MAX_HZ) * dt
        force += (FEEL_GRAIN * grain * self.asphalt * clamp((v - 0.5) / 8.0, 0.0, 1.0)
                  * (1.0 - 0.65 * min(abs(steering), 1.0)) * smooth_noise(2.0 * self.rolled))
        return force, friction


def rim_degrees(config, raw):
    """The rim angle in degrees (+ = right) from a raw steering axis reading, None without a steering axis."""
    binding = config["bindings"].get("steering")
    if not binding:
        return None
    half = config.get("ffb_wheel_degrees", 900.0) / 2.0
    offset, right = raw - binding["center"], binding["right"] - binding["center"]
    if offset * right >= 0:
        return half * offset / right
    return -half * offset / (binding["left"] - binding["center"])


class ForceFeedback:
    """Turns the world's torque / rumble into device levels, with filtering and safety fades."""

    def __init__(self, settings, factory=open_haptic, hint=None):
        """factory(settings, hint) opens the device (open_haptic, or a stub in tests)."""
        self.settings = settings
        self.factory = factory
        self.hint = hint
        self.opened_for = None   # the steering device the open device was chosen for
        self.device = None
        self.state = "off"
        self.why = "disabled in the settings" if not settings["ffb_enabled"] else ""
        self.lock = threading.RLock()
        self.level = self.filtered = self.rumble = self.engine = self.lockup = 0.0
        self.sample = None
        self.sample_at = None
        self.stopped = True
        self.last_tick = None
        self.test_started = self.test_until = None
        self.engine_hz = None
        self.shifts_seen = -1    # the world's gear-change count at the last sample (-1 = unknown)
        self.kick_at = None      # when the current shift kick started
        self.tyres = TyreFeel()
        self.rim, self.rim_at = None, None     # the real rim angle (degrees), and when it was read
        self.feel = self.friction = self.feel_on = 0.0

    def note_rim(self, degrees, now):
        """The drive loop read the wheel: where the rim stands (None = no steering axis)."""
        self.rim, self.rim_at = degrees, now

    def tyre_feel(self, now, dt, sign, active):
        """Work out self.feel / self.friction: the tyres' weight and the road's grain."""
        rim_ok = self.rim is not None and now - self.rim_at <= FEEL_STALE_S
        self.feel_on = approach(self.feel_on, 1.0 if active and rim_ok else 0.0, (2.0 if active else FFB_FADE_PER_S) * dt)
        if self.feel_on <= 0.0 or self.sample is None or not rim_ok:
            self.tyres.reset()
            self.feel = approach(self.feel, 0.0, FFB_FADE_PER_S * dt)
            self.friction = 0.0
            return
        force, friction = self.tyres.step(
            self.rim, abs(self.sample.speed), self.sample.surface, self.level,
            self.settings.get("ffb_tyre_weight", 0.0), self.settings.get("ffb_road_grain", 0.0),
            self.settings["ffb_gain"], getattr(self.device, "can_friction", False), dt)
        self.feel, self.friction = force * sign * self.feel_on, friction * self.feel_on

    def test_nudge(self, now, seconds=1.2):
        """Settings window: push the rim one way, then the other (only when the world isn't driving it)."""
        with self.lock:
            if self.fresh(now):
                return "Test skipped: the car is sending force feedback right now (stop the car first)."
            if self.device is None and self.settings.get("ffb_enabled", True):
                self._open(now)          # look again: G HUB started, wheel re-plugged, other game closed...
            if self.device is None:
                return "Test skipped: no force feedback device (%s)." % (self.why or self.state)
            self.test_started, self.test_until = now, now + seconds
            return "Test: the rim should push %s first, then %s." % (
                ("LEFT", "RIGHT") if self.settings["ffb_invert"] else ("RIGHT", "LEFT"))

    def settings_changed(self, now):
        """Settings window: apply settings that need more than re-reading (enable, rumble frequency)."""
        with self.lock:
            if self.settings.get("ffb_enabled", True) and self.device is None and self.state != "no device":
                self._open(now)
            dev = self.device
            if dev is not None and hasattr(dev, "rumble_ms"):
                ms = int(round(1000.0 / max(self.settings.get("ffb_rumble_hz", 30.0), 1.0)))
                if ms != dev.rumble_ms:
                    dev.rumble_ms = ms
                    if hasattr(dev, "sent"):
                        dev.sent["rumble"] = -1          # resend the rumble effect with the new period

    def start(self, now):
        """Open the device if force feedback is enabled; returns a one-line description."""
        if self.settings["ffb_enabled"]:
            self._open(now)
        return self.describe()

    def describe(self):
        """One line about the FFB state, for start-up messages."""
        if self.device is not None:
            return ("Force feedback: %s (gain %d%%, rumble %d%%, engine %d%%, lock-up %d%%, shift %d%%, "
                    "cap %d%%%s).") % (
                self.device.name, self.settings["ffb_gain"] * 100,
                self.settings["ffb_rumble_gain"] * 100, self.settings.get("ffb_engine_gain", 0.0) * 100,
                self.settings.get("ffb_lock_gain", 0.0) * 100, self.settings.get("ffb_shift_gain", 0.0) * 100,
                self.settings["ffb_max"] * 100,
                ", inverted" if self.settings["ffb_invert"] else "")
        if self.state == "no device":
            return ("Force feedback: no device yet - %s. Looking again whenever the "
                    "controllers (re)connect." % self.why)
        if self.settings["ffb_enabled"]:
            return "Force feedback: off - %s.\n  %s" % (self.why, FFB_INSTALL_HINT)
        return "Force feedback: off (ffb_enabled is false)."

    def steering_device(self):
        """The wheel bound to steering right now. It can be bound (or changed) while the bridge runs: a new user has
        no bindings at start-up, so the start-up hint alone never found a G29 (2026-12-06)."""
        steering = (self.settings.get("bindings") or {}).get("steering") or {}
        return steering.get("device") or self.hint

    def retry(self, now):
        """Look for the device again if it was missing, or if steering moved to another wheel (call when controllers
        (re)connect or bindings change)."""
        ids = lambda ref: ((ref or {}).get("vid"), (ref or {}).get("pid"))
        if self.device is not None and ids(self.steering_device()) != ids(self.opened_for):
            with self.lock:
                self._drop("steering moved to another wheel")
        if self.device is None and self.state == "no device":
            self._open(now)
            return self.describe()
        return None

    def _open(self, now):
        """Try to open the device."""
        try:
            self.opened_for = self.steering_device()
            self.device = self.factory(self.settings, self.opened_for)
            self.state, self.why = "waiting", ""
        except FfbUnavailable as exc:
            self.state, self.why = "off", str(exc)
        except FfbError as exc:
            self.state, self.why = "no device", str(exc)
        except Exception as exc:   # anything odd from the SDL wrapper: run without FFB
            self.state, self.why = "no device", "%s: %s" % (type(exc).__name__, exc)

    def on_event(self, event, now):
        """Take an [LSFFB] event (FfbSample or FFB_STOP)."""
        with self.lock:
            if event == FFB_STOP:
                self.stopped = True
            elif isinstance(event, FfbSample):
                if event.shifts < 0:
                    self.shifts_seen = -1
                else:
                    if self.shifts_seen >= 0 and event.shifts != self.shifts_seen and self.fresh(now):
                        self.kick_at = now               # a gear change since the last (recent) sample
                    self.shifts_seen = event.shifts
                self.sample, self.sample_at, self.stopped = event, now, False

    def shift_kick(self, now):
        """Buzz level of the gear shift kick right now (0 when none is playing)."""
        if self.kick_at is None:
            return 0.0
        t = now - self.kick_at
        gain = self.settings.get("ffb_shift_gain", 0.0)
        if t < 0.0 or t >= SHIFT_KICK_S or gain <= 0.0:
            self.kick_at = None
            return 0.0
        return gain * (1.0 - 0.5 * t / SHIFT_KICK_S)

    def fresh(self, now):
        """True while the world is sending force feedback."""
        return (not self.stopped and self.sample_at is not None
                and now - self.sample_at <= FFB_TIMEOUT_S)

    def tick(self, now):
        """Advance the filters and send the levels (call at the polling rate)."""
        with self.lock:
            dt = 0.0 if self.last_tick is None else clamp(now - self.last_tick, 0.0, 0.1)
            self.last_tick = now
            if self.device is None:      # (no retries here: opening can take ~0.4 s)
                self.level = self.filtered = self.rumble = self.engine = self.lockup = 0.0
                return
            cap = self.settings["ffb_max"]
            if not self.settings.get("ffb_enabled", True):          # switched off live: no force
                self.level = self.filtered = self.rumble = self.engine = self.lockup = 0.0
                self.state = "off (switched off)"
                self.feel = self.friction = self.feel_on = 0.0
                self._send(0.0, 0.0)
                return
            if self.test_until is not None and now < self.test_until:   # settings-window test nudge
                half = (self.test_until - self.test_started) / 2.0
                strength = clamp(max(self.settings["ffb_gain"], 0.15) * 0.4, 0.0, cap)
                self.level = strength if now - self.test_started < half else -strength
                if self.settings["ffb_invert"]:
                    self.level = -self.level
                self.state = "test"
                self.feel = self.friction = self.feel_on = 0.0
                self._send(self.level, 0.0)
                return
            self.test_until = None
            if self.fresh(now):
                sign = -1.0 if self.settings["ffb_invert"] else 1.0
                raw = self.sample.torque * self.settings["ffb_gain"] * sign
                minf = self.settings.get("ffb_min_force", 0.0)
                if minf > 0.0 and abs(raw) > 0.002:        # lift small forces out of the wheel's dead spot
                    raw = math.copysign(minf + (1.0 - minf) * abs(raw), raw)
                target = clamp(raw, -cap, cap)
                tau = max(self.settings.get("ffb_smoothing_ms", FFB_LOWPASS_S * 1000.0), 0.0) / 1000.0
                self.filtered = (target if tau <= 0.0 else
                                 self.filtered + (target - self.filtered) * (1.0 - math.exp(-dt / tau)))
                self.level = approach(self.level, self.filtered, FFB_SLEW_PER_S * dt)
                rumble = self.sample.rumble * self.settings["ffb_rumble_gain"]
                self.rumble = approach(self.rumble, rumble, FFB_RUMBLE_SLEW_PER_S * dt)
                engine, self.engine_hz = engine_vibration(self.sample, self.settings.get("ffb_engine_gain", 0.0),
                                                          self.settings.get("ffb_engine_hz", 60.0))
                self.engine = approach(self.engine, engine, FFB_ENGINE_SLEW_PER_S * dt)
                lockup = self.sample.lock * self.settings.get("ffb_lock_gain", 0.0)
                self.lockup = approach(self.lockup, lockup, FFB_LOCK_SLEW_PER_S * dt)
                self.state = "active"
                self.tyre_feel(now, dt, sign, True)
                kick = self.shift_kick(now)
            else:
                kick, self.kick_at = 0.0, None
                self.filtered = 0.0
                self.level = approach(self.level, 0.0, FFB_FADE_PER_S * dt)
                self.rumble = approach(self.rumble, 0.0, FFB_FADE_PER_S * dt)
                self.engine = approach(self.engine, 0.0, FFB_FADE_PER_S * dt)
                self.lockup = approach(self.lockup, 0.0, FFB_FADE_PER_S * dt)
                self.state = "waiting"
                self.tyre_feel(now, dt, 1.0, False)
            self.level = clamp(self.level, -cap, cap)
            force = self.level
            room = max(0.0, cap - abs(force))            # the steering force always comes first
            lock_out = min(max(self.lockup, kick), room)  # the shift kick plays on the lock-up buzz
            left = max(0.0, room - lock_out)
            feel = clamp(self.feel, -left, left)          # the tyre feel only uses what steering and brakes leave
            force += feel
            left = max(0.0, left - abs(feel))
            rumble_out = min(self.rumble, left)
            engine_out = min(self.engine, max(0.0, left - rumble_out))
            sample = self.sample
            if engine_out > 0.0 and sample is not None and sample.redline > 0.0 \
                    and sample.rpm >= sample.redline - 80.0 and (now * ENGINE_LIMITER_HZ) % 1.0 >= 0.5:
                engine_out *= 0.15                                    # rev limiter: stutter
            self._send(force, rumble_out, engine_out, self.engine_hz, lock_out, min(self.friction, cap))

    def _send(self, force, rumble, engine=0.0, engine_hz=None, lock=0.0, friction=0.0):
        """Pass levels to the device; a failing device is dropped and looked for again later."""
        try:
            self.device.set_levels(force, rumble, engine, engine_hz, lock)
            if getattr(self.device, "can_friction", False):
                self.device.set_friction(friction)
        except FfbError as exc:
            self._drop("lost the device (%s)" % exc)
        except Exception as exc:
            self._drop("%s: %s" % (type(exc).__name__, exc))

    def _drop(self, why):
        """Forget the device after an error."""
        device, self.device = self.device, None
        self.state, self.why = "no device", why
        try:
            device.close()
        except Exception:
            pass

    def zero_now(self):
        """Force 0 immediately (the drive loop is stopping)."""
        with self.lock:
            self.level = self.filtered = self.rumble = self.engine = self.lockup = 0.0
            self.feel = self.friction = self.feel_on = 0.0
            self.stopped = True
            if self.device is not None:
                self._send(0.0, 0.0)

    def close(self):
        """Stop everything and release the device. Safe from any thread, safe to repeat."""
        with self.lock:
            device, self.device = self.device, None
            if device is not None:
                try:
                    device.set_levels(0.0, 0.0)
                except Exception:
                    pass
                try:
                    device.close()
                except Exception:
                    pass
            if self.state != "off":
                self.state, self.why = "off", "closed"

    def status(self, link, now):
        """Status-line fragment: FFB state, torque, log line rate and age."""
        if self.state == "off" and not self.settings["ffb_enabled"]:
            text = "FFB off"
        elif self.state == "off":
            text = "FFB off (no pysdl2)"
        elif self.state == "no device":
            text = "FFB no device"
        elif self.state == "active":
            text = "FFB T%+.2f R%.2f E%.2f L%.2f" % (self.level, self.rumble, self.engine, self.lockup)
        elif link is not None and link.stopped and link.lines:
            text = "FFB idle (car: off)"
        else:
            text = "FFB waiting for VRChat log"
        return text


class Extras:
    """Everything beyond the four OSC channels: log link, deadzone compensation, FFB, hotkeys."""

    def __init__(self, settings, config_path=None, link=None, ffb=None):
        """link: WorldLink or None; ffb: ForceFeedback or None."""
        self.link = link
        self.ffb = ffb
        self.meter = DeadzoneMeter()
        self.dz = DeadzoneControl(settings, config_path)
        self.estimate = None
        self.next_estimate = 0.0
        self.messages = []
        self.log_file = ""
        self.latency_said = (-1.0, 0.0)   # (value reported, earliest time for the next report)
        self.seat_gate = bool(settings.get("seat_gate", True))
        self.gate_open = None             # None = not decided yet, then True / False

    def inputs_allowed(self, now):
        """Wheel inputs go to VRChat only while you sit in a car (unless the seat gate is off)."""
        if not self.seat_gate:
            return True
        return self.link is not None and self.link.in_car(now)

    def set_gate(self, allowed, output):
        """Open or close the seat gate; closing releases every channel once. True if it changed."""
        if allowed == self.gate_open:
            return False
        first = self.gate_open is None
        self.gate_open = allowed
        if not allowed:
            output.zero()
            self.messages.append("Wheel inputs off until you sit in a car." if first else
                                 "Out of the car - wheel inputs off (outputs released).")
        else:
            self.messages.append("Wheel inputs on." if not self.seat_gate else
                                 "In the car - wheel inputs on.")
        return True

    def shape(self, steer, drive):
        """The (steering, drive) values to send, after deadzone compensation."""
        return self.dz.apply(steer, drive)

    def note_rim(self, config, ids, states, now):
        """Tell the force feedback where the rim really is (before tick)."""
        binding = config["bindings"].get("steering")
        state = states.get(ids.get("steering")) if binding else None
        if self.ffb is not None and state is not None:
            self.ffb.note_rim(rim_degrees(config, state.axes[AXIS_NAMES.index(binding["axis"])]), now)

    def feel_step(self, config, ids):
        """A function for Ticker.wait: read the rim again and refresh the force. None if not needed."""
        if self.ffb is None or self.ffb.device is None or "steering" not in ids or not config["bindings"].get("steering"):
            return None
        dev_id = ids["steering"]

        def step(now):
            state = read_joystick(dev_id)
            if state is not None:
                self.note_rim(config, ids, {dev_id: state}, now)
                self.ffb.tick(now)
        return step

    def tick(self, sent_steer, sent_drive, now):
        """After sending: record it, read the log, update the estimate and the force feedback."""
        self.meter.note_sent(round(sent_steer, 4), round(sent_drive, 4), now)
        if self.link is not None:
            events = self.link.poll(now)
            for event in events:
                if self.ffb is not None:
                    self.ffb.on_event(event, now)
            samples = [e for e in events if isinstance(e, FfbSample)]
            if samples:
                self.meter.note_received(samples[-1], now)
            name = self.link.file_name()
            if name != self.log_file:     # (measurements are kept: VRChat's deadzone stays)
                self.log_file = name
                if name:
                    self.messages.append("Following VRChat log %s" % name)
            if now >= self.next_estimate:
                self.next_estimate = now + 0.25
                self.estimate = self.meter.estimate()
                news = self.dz.follow(self.estimate, now)
                if news:
                    self.messages.append(news)
                latency = self.meter.latency
                if self.meter.latency_measured and now >= self.latency_said[1] and (
                        abs(latency - self.latency_said[0]) > 0.03):
                    self.latency_said = (latency, now + 30.0)
                    self.messages.append("Log latency (steering sent -> world's log line read): "
                                         "about %.0f ms." % (latency * 1000))
        if self.ffb is not None:
            self.ffb.tick(now)
        window = getattr(self, "ffb_window", None)
        if window is not None:
            window.poll(now)

    def key(self, ch, now):
        """Handle a console key; any message is queued for printing."""
        news = self.dz.key(ch, now)
        if news:
            self.messages.append(news)

    def take_messages(self):
        """Messages to print above the status line."""
        messages, self.messages = self.messages, []
        return messages

    def status(self, now):
        """Status-line fragment."""
        parts = [self.dz.status(self.estimate)]
        if not self.seat_gate:
            parts.append("seat: inputs always on")
        else:
            parts.append("seat: in car, inputs on" if self.inputs_allowed(now) else "seat: not in a car, inputs off")
        if self.ffb is not None:
            parts.append(self.ffb.status(self.link, now))
        if self.link is not None:
            age = self.link.age_ms(now)
            if age is None:
                parts.append("log: no [LSFFB] yet" if self.link.file_name() else "log: not found")
            else:
                parts.append("log %2.0f/s age %s" % (
                    self.link.rate(now), "%.0fms" % age if age < 10000 else ">10s"))
        return " | ".join(parts)

    def stop_outputs(self):
        """The drive loop stopped: no force on the wheel."""
        if self.ffb is not None:
            self.ffb.zero_now()

    def close(self, now=None):
        """At exit: close the settings window, release the FFB device and keep a measured compensation."""
        window = getattr(self, "ffb_window", None)
        if window is not None:
            window.stop()
        if self.ffb is not None:
            self.ffb.close()
        self.dz.finish(time.perf_counter() if now is None else now)
        if self.link is not None and hasattr(self.link.follower, "close"):
            self.link.follower.close()


def make_link(settings):
    """WorldLink following the VRChat log folder from the settings."""
    folder = settings["vrchat_log_dir"] or default_log_dir()
    return WorldLink(LogFollower(folder))


FFB_WINDOW_KEYS = ("ffb_enabled", "ffb_invert", "ffb_gain", "ffb_max", "ffb_rumble_gain", "ffb_rumble_hz",
                   "ffb_engine_gain", "ffb_engine_hz", "ffb_lock_gain", "ffb_shift_gain", "ffb_smoothing_ms",
                   "ffb_min_force", "ffb_tyre_weight", "ffb_road_grain")
FFB_WINDOW_SLIDERS = (  # (setting, label, slider min, slider max, display scale, unit, help)
    ("ffb_gain", "Strength", 0, 100, 100.0, "%", "How strongly the car's steering forces are sent to the wheel."),
    ("ffb_max", "Max force", 0, 100, 100.0, "%", "Hard cap on the total force (protects you and the wheel)."),
    ("ffb_rumble_gain", "Kerb / grass rumble", 0, 100, 100.0, "%", "Vibration on kerbs, dirt and grass."),
    ("ffb_rumble_hz", "Rumble frequency", 5, 100, 1.0, " Hz", "Higher = finer buzz, lower = coarser shake."),
    ("ffb_engine_gain", "Engine vibration", 0, 100, 100.0, "%", "Engine buzz that follows the revs (0 = off)."),
    ("ffb_engine_hz", "Engine vibration pitch", 15, 120, 1.0, " Hz", "Buzz frequency at the redline; lower = coarser."),
    ("ffb_lock_gain", "Brake lock-up", 0, 100, 100.0, "%", "Buzz as the brakes near locking, full when locked."),
    ("ffb_shift_gain", "Gear shift kick", 0, 100, 100.0, "%", "A short buzz on every gear change (no pull)."),
    ("ffb_smoothing_ms", "Smoothing", 0, 150, 1.0, " ms", "Filters small steps; more = softer but slower."),
    ("ffb_min_force", "Minimum force", 0, 30, 100.0, "%", "Lifts small forces past a wheel's dead spot."),
)
# The tyre feel sliders stand first in their column of the settings window.
FFB_WINDOW_SLIDERS = (FFB_WINDOW_SLIDERS[:2] + (
    ("ffb_tyre_weight", "Tyre weight", 0, 100, 100.0, "%", "Heavy rim when parked, thicker steering when driving."),)
    + FFB_WINDOW_SLIDERS[2:5] + (
    ("ffb_road_grain", "Road grain", 0, 100, 100.0, "%", "Fine roughness of the asphalt, felt as the tyres move."),)
    + FFB_WINDOW_SLIDERS[5:])


def _write_json_atomic(path, data):
    """Write JSON so a reader never sees half a file."""
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class FfbWindowLink:
    """Bridge side of the force feedback settings window.

    The window runs as its own small process (tkinter must own its main thread; a crash or close of
    the window can never stop the bridge). Two files in a temp folder connect them:
      cmd.json    window -> bridge: {"seq", "settings": {FFB keys}, "test": n}
      status.json bridge -> window: {"seq", "settings": {...}, "level", "state", "device", "message"}
    The bridge reads cmd.json 5x per second and writes status.json 10x per second.
    """

    def __init__(self, settings, ffb, config_path, extras):
        self.settings, self.ffb, self.path, self.extras = settings, ffb, config_path, extras
        self.dir = Path(tempfile.gettempdir()) / ("LagunaSecaFFB_%d" % os.getpid())
        self.cmd, self.status = self.dir / "cmd.json", self.dir / "status.json"
        self.proc = None
        self.cmd_seq = 0
        self.tests = 0
        self.next_read = self.next_write = 0.0
        self.message = ""
        self.seq = 0

    def start(self):
        try:
            import tkinter  # noqa: F401  (only to check it exists; the window process imports it)
        except ImportError:
            return "FFB settings window: not available (tkinter is missing) - use the config file."
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._write_status(time.perf_counter())
            import subprocess
            args = [sys.executable, str(Path(__file__).resolve()), "--ffb-window-process", str(self.dir)]
            if self.path is not None:
                args += ["--config", str(self.path)]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.proc = subprocess.Popen(args, creationflags=flags)
        except Exception as exc:
            return "FFB settings window: could not start (%s)." % exc
        return "FFB settings window opened (move the sliders while driving; Save keeps them)."

    def _write_status(self, now):
        f = self.ffb
        self.seq += 1
        data = {"seq": self.seq, "settings": {k: self.settings[k] for k in FFB_WINDOW_KEYS},
                "level": round(f.level if f.device is not None else 0.0, 4), "state": f.state,
                "device": getattr(f.device, "name", "") if f.device is not None else (f.why or "none"),
                "message": self.message}
        try:
            _write_json_atomic(self.status, data)
        except OSError:
            pass

    def poll(self, now):
        """Call from the drive loop: apply window changes, publish the live state."""
        if self.proc is None:
            return
        if now >= self.next_read:
            self.next_read = now + 0.2
            cmd = _read_json(self.cmd)
            if cmd and cmd.get("seq", 0) > self.cmd_seq:
                self.cmd_seq = cmd["seq"]
                changed = []
                for k, v in (cmd.get("settings") or {}).items():
                    if k in FFB_WINDOW_KEYS and self.settings.get(k) != v:
                        lo, hi = SETTING_LIMITS.get(k, (None, None))
                        self.settings[k] = bool(v) if isinstance(DEFAULT_SETTINGS[k], bool) else (
                            clamp(float(v), lo, hi) if lo is not None else v)
                        changed.append(k)
                if changed:
                    self.ffb.settings_changed(now)
                if cmd.get("test", 0) > self.tests:
                    self.tests = cmd["test"]
                    self.message = self.ffb.test_nudge(now)
                    self.extras.messages.append(self.message)
                note = cmd.get("note")
                if note:
                    self.extras.messages.append(note)
        if now >= self.next_write:
            self.next_write = now + 0.1
            self._write_status(now)

    def stop(self):
        """Bridge exit: close the window process and remove the temp files."""
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(2.0)
            except Exception:
                pass
        self.proc = None
        shutil.rmtree(self.dir, ignore_errors=True)


def run_ffb_window_process(folder, config_path=None):
    """The window process: tkinter in its own main thread, talking to the bridge through two files."""
    import tkinter as tk
    from tkinter import ttk
    folder = Path(folder)
    cmd_path, status_path = folder / "cmd.json", folder / "status.json"
    status = _read_json(status_path) or {}
    settings = dict({k: DEFAULT_SETTINGS[k] for k in FFB_WINDOW_KEYS}, **(status.get("settings") or {}))
    state = {"seq": 0, "test": 0, "note": "", "last_status": 0, "missing": 0}

    def send(note=""):
        state["seq"] += 1
        state["note"] = note
        try:
            _write_json_atomic(cmd_path, {"seq": state["seq"], "settings": settings,
                                          "test": state["test"], "note": note})
        except OSError:
            pass

    root = tk.Tk()
    root.title("Laguna Seca - Force Feedback")
    root.resizable(False, False)
    frm = ttk.Frame(root, padding=12)
    frm.grid()
    enabled = tk.BooleanVar(value=bool(settings["ffb_enabled"]))
    invert = tk.BooleanVar(value=bool(settings["ffb_invert"]))
    note = tk.StringVar(value="Changes apply immediately. Save keeps them for next time.")
    live = tk.StringVar(value="Waiting for the bridge...")
    dev = tk.StringVar(value="")

    def on_toggle():
        settings["ffb_enabled"], settings["ffb_invert"] = bool(enabled.get()), bool(invert.get())
        msg = "Force feedback %s%s." % ("on" if settings["ffb_enabled"] else "off",
                                       ", direction inverted" if settings["ffb_invert"] else "")
        note.set(msg)
        send(msg)

    ttk.Checkbutton(frm, text="Force feedback on", variable=enabled, command=on_toggle).grid(
        row=0, column=0, sticky="w")
    ttk.Checkbutton(frm, text="Invert direction", variable=invert, command=on_toggle).grid(
        row=0, column=1, sticky="w")
    sliders = {}

    def show(key):
        var, scale, unit, lab = sliders[key]
        lab.configure(text="%.0f%s" % (var.get(), unit))

    def on_slide(key):
        var, scale, unit, lab = sliders[key]
        lo, hi = SETTING_LIMITS.get(key, (-1e9, 1e9))
        settings[key] = clamp(round(var.get()) / scale, lo, hi)
        show(key)
        send()

    for i, (key, label, lo, hi, scale, unit, tip) in enumerate(FFB_WINDOW_SLIDERS, start=1):
        ttk.Label(frm, text=label, width=20).grid(row=2 * i - 1, column=0, sticky="w", pady=(8, 0))
        lab = ttk.Label(frm, width=8, anchor="e")
        lab.grid(row=2 * i - 1, column=2, sticky="e", pady=(8, 0))
        var = tk.DoubleVar(value=float(settings[key]) * scale)
        ttk.Scale(frm, from_=lo, to=hi, orient="horizontal", length=260, variable=var,
                  command=lambda _v, k=key: on_slide(k)).grid(row=2 * i - 1, column=1, sticky="we", pady=(8, 0))
        ttk.Label(frm, text=tip, foreground="#666").grid(row=2 * i, column=0, columnspan=3, sticky="w")
        sliders[key] = (var, scale, unit, lab)
        show(key)
    n = 2 * len(FFB_WINDOW_SLIDERS) + 1
    ttk.Label(frm, textvariable=live, font=("Consolas", 10)).grid(row=n, column=0, columnspan=3,
                                                                  sticky="w", pady=(10, 0))
    ttk.Label(frm, textvariable=dev, foreground="#666").grid(row=n + 1, column=0, columnspan=3, sticky="w")

    def on_test():
        state["test"] += 1
        send()

    def on_defaults():
        for k in FFB_WINDOW_KEYS:
            settings[k] = DEFAULT_SETTINGS[k]
        for k, (var, scale, unit, lab) in sliders.items():
            var.set(settings[k] * scale)
            show(k)
        enabled.set(bool(settings["ffb_enabled"]))
        invert.set(bool(settings["ffb_invert"]))
        note.set("Defaults restored (not saved yet).")
        send("FFB defaults restored (not saved yet).")

    def on_save():
        ok = config_path is not None and save_settings_to_file(config_path, dict(settings))
        msg = ("Saved to %s." % Path(config_path).name) if ok else "Could not save the config file."
        note.set(msg)
        send(msg)

    bar = ttk.Frame(frm)
    bar.grid(row=n + 2, column=0, columnspan=3, sticky="we", pady=(10, 0))
    ttk.Button(bar, text="Test", command=on_test).pack(side="left")
    ttk.Button(bar, text="Defaults", command=on_defaults).pack(side="left", padx=6)
    ttk.Button(bar, text="Save", command=on_save).pack(side="right")
    ttk.Label(frm, textvariable=note, foreground="#245").grid(row=n + 3, column=0, columnspan=3,
                                                             sticky="w", pady=(8, 0))

    def tick():
        st = _read_json(status_path)
        if st is None:
            state["missing"] += 1
            if state["missing"] > 30:          # bridge gone for 3 s: close
                root.destroy()
                return
        else:
            state["missing"] = 0
            if st.get("seq", 0) != state["last_status"]:
                state["last_status"] = st.get("seq", 0)
                lvl = float(st.get("level", 0.0))
                k = min(20, int(round(abs(lvl) * 20)))
                left = ("#" * k if lvl < 0 else "").rjust(20)
                right = ("#" * k if lvl > 0 else "").ljust(20)
                live.set("Force %+4.0f%%  [%s|%s]  %s" % (lvl * 100, left, right, st.get("state", "")))
                dev.set("Device: %s" % st.get("device", ""))
                m = st.get("message", "")
                if m and m != state.get("shown_msg"):
                    state["shown_msg"] = m
                    note.set(m)
        root.after(100, tick)

    root.after(100, tick)
    root.mainloop()
    return 0


def make_extras(settings, config_path, with_ffb=True, factory=None):
    """Build the Extras for run mode (opens the FFB device)."""
    link = make_link(settings)
    ffb = None
    if with_ffb:
        steering = settings.get("bindings", {}).get("steering") or {}
        ffb = ForceFeedback(settings, factory or open_haptic, steering.get("device"))
        print(ffb.start(time.perf_counter()))
    return Extras(settings, config_path, link, ffb)


# ----------------------------------------------------------------------------
# Console helpers
# ----------------------------------------------------------------------------

class StatusLine:
    """A console line that rewrites itself in place (or prints once a second when piped)."""

    def __init__(self):
        """Pick the refresh interval for the kind of output we have."""
        self.in_place = sys.stdout.isatty()
        self.interval = 0.1 if self.in_place else 1.0
        self.next_time = 0.0
        self.width = 0

    def show(self, text, now=None):
        """Display text, at most once per refresh interval."""
        now = time.perf_counter() if now is None else now
        if now < self.next_time:
            return
        self.next_time = now + self.interval
        if self.in_place:
            text = text[:shutil.get_terminal_size((100, 25)).columns - 1]
            sys.stdout.write("\r" + text.ljust(self.width))
            self.width = len(text)
        else:
            sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def end(self):
        """Move below the status line so normal printing can continue."""
        if self.in_place and self.width:
            sys.stdout.write("\n")
        self.width = 0
        self.next_time = 0.0


class Ticker:
    """Fixed-rate loop timer that does not accumulate drift."""

    def __init__(self, rate_hz):
        """Start ticking now at rate_hz."""
        self.period = 1.0 / rate_hz
        self.next_tick = time.perf_counter()

    def wait(self, between=None):
        """Sleep until the next tick (resynchronising if we fell far behind).

        between(now): called in between as often as FEEL_HZ needs (the tyre feel is quicker than the main loop)."""
        self.next_tick += self.period
        if between is not None:
            steps = int(round(self.period * FEEL_HZ))
            for k in range(1, steps):
                delay = self.next_tick - self.period * (1.0 - k / steps) - time.perf_counter()
                if delay <= 0.0:
                    continue
                time.sleep(delay)
                between(time.perf_counter())
        delay = self.next_tick - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        elif delay < -0.25:
            self.next_tick = time.perf_counter()


def format_status(steer, throttle, brake, output, rate, extras=None, sent_steer=None, now=0.0):
    """The live status text shown while driving."""
    held = (" [UP]" if output.up.sent else "") + (" [DOWN]" if output.down.sent else "")
    no_listener = " | NO LISTENER" if output.sender.listening is False else ""
    if extras is None:
        return ("Steer %+.2f | Thr %3.0f%% | Brk %3.0f%% | Drive %+.2f | Shifts up %d down %d%s | "
                "%3.0f pkt/s%s" % (
                    steer, throttle * 100, brake * 100, clamp(throttle - brake, -1.0, 1.0),
                    output.up.count, output.down.count, held, rate, no_listener))
    sent = "" if sent_steer is None or sent_steer == steer else ">%+.3f" % sent_steer
    return ("St %+.3f%s Thr%3.0f%% Brk%3.0f%% Sh%d/%d%s %3.0f/s%s | %s" % (
        steer, sent, throttle * 100, brake * 100, output.up.count, output.down.count, held,
        rate, no_listener, extras.status(now)))


def report(status, output, controls, now, extras=None, sent_steer=None):
    """Refresh the status line and mention it when the OSC listener appears or disappears."""
    news = [output.sender.listener_news(now)]
    if extras is not None:
        news += extras.take_messages()
    news = [line for line in news if line]
    if news:
        status.end()
        print("\n".join(news))
    rate = output.sender.packets_per_second(now)
    status.show(format_status(controls[0], controls[1], controls[2], output, rate, extras,
                              sent_steer, now), now)


def poll_key():
    """Return a key waiting in the console ('' if none) without blocking."""
    if msvcrt is None or not msvcrt.kbhit():
        return ""
    key = msvcrt.getwch()
    if key in ("\x00", "\xe0"):     # arrow / function keys arrive as two codes
        msvcrt.getwch()
        return ""
    if key == "\x03":
        raise KeyboardInterrupt
    return key


def flush_keys():
    """Throw away keys typed before a prompt, so a stray Enter does not answer it."""
    while msvcrt is not None and msvcrt.kbhit():
        msvcrt.getwch()


def ask(prompt):
    """Ask for a line of text; closed input counts as cancelling."""
    flush_keys()
    try:
        return input(prompt)
    except EOFError:
        raise KeyboardInterrupt from None


def pause(seconds, stop_at=None):
    """Sleep for seconds but not past stop_at; returns False once stop_at has been reached."""
    if stop_at is not None:
        seconds = min(seconds, stop_at - time.perf_counter())
        if seconds <= 0:
            return False
    time.sleep(seconds)
    return True


def enable_ansi():
    """Turn on ANSI escape handling in the Windows console; True if cursor codes will work."""
    if not sys.stdout.isatty():
        return False
    if os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel32.GetStdHandle(-11))
    mode = ctypes.c_uint()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))


_console_handlers = []   # keeps the ctypes callbacks alive


def install_exit_handlers(*closers):
    """Run closers (zero OSC, stop force feedback) however the program ends: normal exit,
    Ctrl+Break, or closing the window. Each closer must be safe to call more than once."""
    def close_all():
        for closer in closers:
            try:
                closer()
            except Exception:
                pass

    atexit.register(close_all)

    def interrupt(_signum, _frame):
        raise KeyboardInterrupt

    for name in ("SIGBREAK", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)
    if os.name != "nt":
        return

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def on_console_event(event):
        if event in (2, 5, 6):      # window closed, user logging off, system shutting down
            close_all()
        return 0                    # let Windows / Python carry on with their own handling

    _console_handlers.append(on_console_event)
    ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(on_console_event, 1)


# ----------------------------------------------------------------------------
# Config file
# ----------------------------------------------------------------------------

def check_binding(control, binding):
    """Return a cleaned copy of one saved binding; raises KeyError/TypeError/ValueError if bad."""
    device = binding["device"]
    clean = {"device": {"name": str(device.get("name", "?")), "vid": int(device["vid"]),
                        "pid": int(device["pid"]), "id": int(device.get("id", -1))}}
    if control in PADDLES or control in COMMAND_BY_KEY:
        clean["button"] = int(binding["button"])
        if not 1 <= clean["button"] <= MAX_BUTTONS:
            raise ValueError("button must be 1..%d" % MAX_BUTTONS)
        return clean
    if binding["axis"] not in AXIS_NAMES:
        raise ValueError("axis must be one of %s" % "/".join(AXIS_NAMES))
    clean["axis"] = binding["axis"]
    if control == "steering":
        left, center, right = (int(binding[k]) for k in ("left", "center", "right"))
        if (left - center) * (right - center) >= 0:
            raise ValueError("left and right must be on opposite sides of center")
        clean.update(left=left, center=center, right=right)
    else:
        rest, pressed = int(binding["rest"]), int(binding["pressed"])
        if rest == pressed:
            raise ValueError("rest and pressed must differ")
        clean.update(rest=rest, pressed=pressed)
    return clean


def clean_commands(data):
    """Valid wheel-button command bindings from a config's "commands" section (bad ones dropped)."""
    out = {}
    if isinstance(data, dict):
        for key in COMMAND_KEYS:
            binding = data.get(key)
            if binding:
                try:
                    out[key] = check_binding(key, binding)
                except (AttributeError, KeyError, TypeError, ValueError):
                    pass
    return out


def load_config(path):
    """Read and validate the config file. Raises FileNotFoundError or ConfigError."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as exc:
        raise ConfigError("cannot read it (%s)" % exc) from None
    if not isinstance(data, dict) or not isinstance(data.get("bindings"), dict):
        raise ConfigError("it has no 'bindings' section")
    config = {}
    for key, default in DEFAULT_SETTINGS.items():
        value = data.get(key, default)
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if isinstance(default, (bool, str)):
            if not isinstance(value, type(default)):
                raise ConfigError("'%s' should be %s" % (
                    key, "true or false" if isinstance(default, bool) else "text in quotes"))
        elif not number:
            raise ConfigError("'%s' should be a number" % key)
        else:
            value = type(default)(value)
        config[key] = value
    config["bindings"] = {}
    for control in CONTROLS:
        binding = data["bindings"].get(control)
        try:
            config["bindings"][control] = check_binding(control, binding) if binding else None
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ConfigError("the '%s' calibration is invalid (%r)" % (control, exc)) from None
    if not any(config["bindings"].values()):
        raise ConfigError("no controls are calibrated")
    config["commands"] = clean_commands(data.get("commands"))
    return config


def save_config(path, config):
    """Write the config as pretty JSON (via a temp file, so a crash cannot leave half a file)."""
    data = {"version": CONFIG_VERSION}
    data.update((key, config[key]) for key in DEFAULT_SETTINGS)
    data["bindings"] = config["bindings"]
    data["commands"] = config.get("commands") or {}
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def finalise_settings(config, args):
    """Apply command-line overrides to a copy of config and pull every number into its range."""
    config = dict(config)
    for key in DEFAULT_SETTINGS:
        value = getattr(args, key, None)
        if value is not None:
            config[key] = value
    for key, (low, high) in SETTING_LIMITS.items():
        if not low <= config[key] <= high:
            fixed = clamp(config[key], low, high)
            print("Note: %s = %s is outside %s..%s, using %s."
                  % (key, config[key], low, high, fixed))
            config[key] = fixed
    return config


def obtain_config(path, recalibrate):
    """Load the config, running the wizard if it is missing, broken or a recalibration was asked."""
    config = None
    try:
        config = load_config(path)
    except FileNotFoundError:
        print("No calibration found (%s) - starting the calibration wizard." % path.name)
    except ConfigError as exc:
        print("There is a problem with %s: %s." % (path.name, exc))
        if not sys.stdin.isatty():
            return None
        if ask("Run the calibration wizard now and replace it? [Y/n] ").strip().lower()[:1] == "n":
            print("Left the file alone. Fix or delete it, then start the bridge again.")
            return None
        backup = path.with_name(path.name + ".bak")
        os.replace(path, backup)
        print("The old file was kept as %s." % backup.name)
    if config is not None and not recalibrate:
        return config
    if not sys.stdin.isatty():
        print("Calibration needs an interactive console window.")
        return None
    bindings = run_wizard()
    if bindings is None:
        print("Calibration cancelled - nothing was saved.")
        return None
    config = dict(config or DEFAULT_SETTINGS, bindings=bindings)
    save_config(path, config)
    print("Saved %s" % path)
    return config


# ----------------------------------------------------------------------------
# Calibration wizard
# ----------------------------------------------------------------------------

class AxisTrack:
    """One axis during a wizard step: where it started, how far it went, which way it went first."""

    def __init__(self, device, axis, value):
        """Start tracking axis (0..5) of device at its current raw value."""
        self.device = device
        self.axis = axis
        self.low_limit, self.high_limit = device.axis_range[axis]
        self.span = self.high_limit - self.low_limit
        self.start = self.last = self.lo = self.hi = value
        self.first_dir = 0

    def update(self, value):
        """Fold in a new reading."""
        self.last = value
        self.lo = min(self.lo, value)
        self.hi = max(self.hi, value)
        if self.first_dir == 0 and abs(value - self.start) > 0.05 * self.span:
            self.first_dir = 1 if value > self.start else -1

    @property
    def travel(self):
        """Distance covered so far, as a fraction of the axis range."""
        return (self.hi - self.lo) / self.span

    def finished(self, kind):
        """True once the requested movement has clearly happened and the control is back at rest."""
        if kind == "steering":
            both_ways = min(self.start - self.lo, self.hi - self.start) >= 0.10 * self.span
            return both_ways and abs(self.last - self.start) <= 0.03 * self.span
        return self.travel >= 0.25 and abs(self.last - self.start) <= 0.05 * self.span


def capture_axis(devices, taken, kind):
    """Watch all axes during a wizard step and return the AxisTrack that moved most (or None).

    Ends by itself once that axis has done its movement and settled, or when Enter is pressed.
    taken is a set of (device id, axis index) pairs to ignore.
    """
    tracks = {}
    settled_at = None
    best = None
    line = StatusLine()
    flush_keys()
    while True:
        for device in devices:
            state = read_joystick(device.id)
            if state is None:
                continue
            for axis, value in enumerate(state.axes):
                key = (device.id, axis)
                if key in taken:
                    continue
                if key in tracks:
                    tracks[key].update(value)
                else:
                    tracks[key] = AxisTrack(device, axis, value)
        now = time.perf_counter()
        best = max(tracks.values(), key=lambda track: track.travel, default=None)
        if best is not None and best.travel >= 0.05:
            line.show("  %s axis %s: min %d  max %d  now %d" % (
                best.device.name, AXIS_NAMES[best.axis], best.lo, best.hi, best.last), now)
            if not best.finished(kind):
                settled_at = None
            elif settled_at is None:
                settled_at = now
            elif now - settled_at >= 0.7:
                break
        else:
            best = None
            line.show("  waiting for movement...", now)
        if poll_key() == "\r":
            break
        time.sleep(WIZARD_POLL_S)
    line.end()
    return best


def capture_button(devices, taken):
    """Wait for a new button press on any device; returns (device, button number) or None on Enter.

    taken is a set of (device id, button number) pairs to ignore.
    """
    held = {}
    flush_keys()
    while True:
        for device in devices:
            state = read_joystick(device.id)
            if state is None:
                continue
            fresh = state.buttons & ~held.get(device.id, state.buttons)
            held[device.id] = state.buttons
            for bit in range(MAX_BUTTONS):
                if fresh >> bit & 1 and (device.id, bit + 1) not in taken:
                    return device, bit + 1
        if poll_key() == "\r":
            return None
        time.sleep(WIZARD_POLL_S)


def steering_binding(track):
    """Turn a captured wheel sweep into (binding, None), or (None, why it is unusable)."""
    if track is None:
        return None, "No wheel movement was detected."
    if min(track.start - track.lo, track.hi - track.start) < 0.10 * track.span:
        return None, "The wheel has to go clearly to both sides, left first and then right."
    margin = 0.01 * track.span
    lock_to_lock = (track.lo <= track.low_limit + margin
                    and track.hi >= track.high_limit - margin)
    # A full sweep pins down the true centre (32767 on a 16-bit axis) better than "wherever
    # the wheel happened to be resting"; a partial sweep has to trust the resting position.
    center = (track.lo + track.hi) // 2 if lock_to_lock else track.start
    left, right = (track.lo, track.hi) if track.first_dir < 0 else (track.hi, track.lo)
    return {"device": device_ref(track.device), "axis": AXIS_NAMES[track.axis],
            "left": left, "center": center, "right": right}, None


def pedal_binding(track):
    """Turn a captured pedal press into (binding, None), or (None, why it is unusable)."""
    if track is None:
        return None, "No pedal movement was detected."
    near = 0.15 * (track.hi - track.lo)
    if min(track.start - track.lo, track.hi - track.start) <= near:
        rest = track.start
    else:   # the axis showed a placeholder until first touched: trust where it settled
        rest = track.last
    pressed = track.hi if track.hi - rest >= rest - track.lo else track.lo
    return {"device": device_ref(track.device), "axis": AXIS_NAMES[track.axis],
            "rest": rest, "pressed": pressed}, None


def same_pedal(first, second):
    """True if two pedal bindings are the same axis pressed in the same direction."""
    if not first or not second:
        return False
    same_axis = (first["device"]["id"], first["axis"]) == (second["device"]["id"], second["axis"])
    same_way = (first["pressed"] > first["rest"]) == (second["pressed"] > second["rest"])
    return same_axis and same_way


def describe_binding(control, binding):
    """Readable summary of one calibrated control."""
    if binding is None:
        return "(not set)"
    name = binding["device"]["name"]
    if control == "steering":
        return "%s, axis %s: left %d, centre %d, right %d" % (
            name, binding["axis"], binding["left"], binding["center"], binding["right"])
    if control in PEDALS or control in CLUTCHES:
        note = "  (rests at the high end - handled)" if binding["pressed"] < binding["rest"] else ""
        return "%s, axis %s: released %d, fully pressed %d%s" % (
            name, binding["axis"], binding["rest"], binding["pressed"], note)
    return "%s, %s" % (name, button_name(binding["button"]))


def wait_for_any_device():
    """Wait until at least one controller is connected, explaining and retrying every 2 s."""
    explained = False
    while True:
        devices = enumerate_devices(rescan=explained)
        if devices:
            return devices
        if not explained:
            print(NO_CONTROLLER_HELP)
            explained = True
        time.sleep(RETRY_S)


def calibrate_step(step, bindings):
    """Run one wizard step until it produces a binding or the user skips it (returns None)."""
    control, title, instruction = step
    others = {name: b for name, b in bindings.items() if b and name != control}
    while True:
        devices = wait_for_any_device()
        print("\n--- %s ---" % title)
        if control == "steering":
            ask("Centre the wheel, feet off the pedals, then press Enter to begin... ")
        print(instruction)
        if control in PADDLES:
            taken = {(b["device"]["id"], b["button"]) for n, b in others.items() if n in PADDLES}
            found = capture_button(devices, taken)
            if found is None:
                print("  Skipped.")
                return None
            binding, problem = {"device": device_ref(found[0]), "button": found[1]}, None
        else:
            print("  (finishes by itself when it has seen the movement; or press Enter when done)")
            # Pedals may share one axis (combined-pedal mode), but never the steering axis.
            blockers = PEDALS if control == "steering" else ("steering",)
            taken = {(b["device"]["id"], AXIS_NAMES.index(b["axis"]))
                     for n, b in others.items() if n in blockers}
            kind = "steering" if control == "steering" else "pedal"
            track = capture_axis(devices, taken, kind)
            if kind == "steering":
                binding, problem = steering_binding(track)
            else:
                binding, problem = pedal_binding(track)
                if any(same_pedal(binding, others.get(pedal)) for pedal in PEDALS):
                    binding, problem = None, "That is the same pedal as the other one."
        if binding:
            print("  Detected: " + describe_binding(control, binding))
            return binding
        print("  " + problem)
        answer = ask("  Press Enter to try again, or type S then Enter to skip: ")
        if answer.strip().lower()[:1] == "s":
            return None


def run_wizard():
    """Interactive calibration; returns the bindings dict, or None if cancelled."""
    print("\n=== Calibration ===")
    print("You will be asked to move each control once. Nothing is sent to VRChat meanwhile.")
    devices = wait_for_any_device()
    print("Controllers found:")
    for device in devices:
        print("  " + describe_device(device))
    bindings = dict.fromkeys(CONTROLS)
    for step in WIZARD_STEPS:
        bindings[step[0]] = calibrate_step(step, bindings)
    while True:
        print("\nCalibration summary:")
        for number, (control, title, _instruction) in enumerate(WIZARD_STEPS, 1):
            print("  %d. %-17s %s" % (number, title, describe_binding(control, bindings[control])))
        answer = ask("Press Enter to save, type 1-%d then Enter to redo a step, "
                     "or Q then Enter to cancel: " % len(WIZARD_STEPS)).strip().lower()
        if answer in [str(n) for n in range(1, len(WIZARD_STEPS) + 1)]:
            step = WIZARD_STEPS[int(answer) - 1]
            bindings[step[0]] = calibrate_step(step, bindings)
        elif answer[:1] == "q":
            return None
        elif answer == "" and any(bindings.values()):
            return bindings
        elif answer == "":
            print("Nothing was detected, so there is nothing to save.")


# ----------------------------------------------------------------------------
# Modes
# ----------------------------------------------------------------------------

def resolve_bindings(bindings, devices):
    """Match each calibrated control to a connected joystick slot: ({control: id}, [missing])."""
    ids, missing = {}, []
    for control, binding in bindings.items():
        if binding is None:
            continue
        device = find_device(binding["device"], devices)
        if device is not None:
            ids[control] = device.id
        elif device_label(binding["device"]) not in missing:
            missing.append(device_label(binding["device"]))
    return ids, missing


def command_ids(config):
    """{command key: joystick id} for the wheel-button commands whose device is connected now
    (a missing device just leaves its buttons unused)."""
    commands = config.get("commands") or {}
    if not commands:
        return {}
    ids, _missing = resolve_bindings(commands, enumerate_devices())
    return ids


def wait_for_bindings(bindings, stop_at=None):
    """Wait until every calibrated device is connected: {control: id}, or None if time ran out."""
    said = None
    rescan = False
    while True:
        devices = enumerate_devices(rescan)
        ids, missing = resolve_bindings(bindings, devices)
        if not missing:
            return ids
        if devices:
            message = "Waiting for %s to be connected (retrying every %g s, Ctrl+C to quit)." % (
                " and ".join(missing), RETRY_S)
        else:
            message = NO_CONTROLLER_HELP
        if message != said:
            print(message)
            said = message
        rescan = True
        if not pause(RETRY_S, stop_at):
            return None


def send_controls(controls, output, extras, now, commands=()):
    """One tick of driving: compensate, send OSC, then log / deadzone / FFB work.

    commands: wheel-button command keys held now. Returns the steering value actually sent.
    """
    steer, throttle, brake, upshift, downshift = controls
    if extras is None:
        output.apply(steer, throttle, brake, upshift, downshift, now, commands=commands)
        return steer
    allowed = extras.inputs_allowed(now)
    extras.set_gate(allowed, output)
    if not allowed:                       # not in a car: send nothing, keep following the log
        extras.tick(0.0, 0.0, now)
        return 0.0
    sent_steer, sent_drive = extras.shape(steer, clamp(throttle - brake, -1.0, 1.0))
    output.apply(sent_steer, throttle, brake, upshift, downshift, now, drive=sent_drive, commands=commands)
    extras.tick(sent_steer, sent_drive, now)
    return sent_steer


DRIVE_KEYS_HELP = ("Keys: [ / ] deadzone compensation -/+0.01, 0 = none, S = save it, "
                   "A = auto on/off, Ctrl+C = stop.")


def drive(config, ids, output, stop_at=None, extras=None):
    """Poll at rate_hz and send OSC. True if a device stopped answering, False when time is up."""
    ticker = Ticker(config["rate_hz"])
    status = StatusLine()
    cmd_ids = command_ids(config)
    wanted = sorted(set(ids.values()) | set(cmd_ids.values()))
    controls = (0.0, 0.0, 0.0, False, False)
    sent_steer = 0.0
    failures = 0
    try:
        while stop_at is None or time.perf_counter() < stop_at:
            states = {dev_id: read_joystick(dev_id) for dev_id in wanted}
            now = time.perf_counter()
            if None in states.values():
                failures += 1
                if failures >= MAX_READ_FAILURES:
                    return True
                if extras is not None:
                    extras.tick(sent_steer, 0.0, now)   # keep fading / following the log
            else:
                failures = 0
                controls = read_controls(config, ids, states)
                held = read_commands(config, cmd_ids, states)
                if clutch_pressed(config, ids, states):
                    held.add("clutch")
                if extras is not None:
                    extras.note_rim(config, ids, states, now)
                sent_steer = send_controls(controls, output, extras, now, held)
            if extras is not None:
                key = poll_key()
                if key:
                    extras.key(key, now)
            report(status, output, controls, now, extras, sent_steer)
            ticker.wait(extras.feel_step(config, ids) if extras is not None else None)
        return False
    finally:
        if extras is not None:
            extras.stop_outputs()
        status.end()


def run_bridge(config, sender, duration=0.0, extras=None):
    """Run mode: wait for the calibrated controllers, drive, and recover from unplugging."""
    output = CarOutput(sender, config["shift_min_pulse_ms"] / 1000.0)
    stop_at = time.perf_counter() + duration if duration > 0 else None
    while True:
        ids = wait_for_bindings(config["bindings"], stop_at)
        if ids is None:
            return
        print("Controllers connected - driving. Press Ctrl+C to stop.")
        if extras is not None:
            if extras.ffb is not None:
                news = extras.ffb.retry(time.perf_counter())
                if news:
                    print(news)
            print(DRIVE_KEYS_HELP)
        try:
            lost = drive(config, ids, output, stop_at, extras)
        finally:
            output.zero()
        if not lost:
            return
        print("A controller stopped responding - outputs zeroed. Waiting for it to come back...")


def run_test(settings, sender, duration=0.0):
    """Send a slow steering sweep with throttle and brake pulses; needs no hardware."""
    output = CarOutput(sender, settings["shift_min_pulse_ms"] / 1000.0)
    ticker = Ticker(settings["rate_hz"])
    status = StatusLine()
    start = time.perf_counter()
    try:
        while True:
            now = time.perf_counter()
            elapsed = now - start
            if 0 < duration <= elapsed:
                break
            phase = elapsed % TEST_CYCLE_S
            steer = math.sin(2 * math.pi * elapsed / TEST_CYCLE_S)
            throttle = 0.6 * min(1.0, phase / 0.5) if phase < 3.0 else 0.0
            brake = 0.5 if 4.0 <= phase < 5.5 else 0.0
            output.apply(steer, throttle, brake, False, False, now)
            report(status, output, (steer, throttle, brake), now)
            ticker.wait()
    finally:
        status.end()
        output.zero()


PROBE_STEP = 0.025
PROBE_PEAK = 0.30
PROBE_HOLD_S = 0.4


def probe_schedule():
    """Steering staircase for --probe-deadzone: 0 -> 0.3 -> 0 -> -0.3 -> 0, each step held."""
    steps = int(round(PROBE_PEAK / PROBE_STEP))
    up = [k * PROBE_STEP for k in range(1, steps + 1)]
    values = [0.0] * 3 + up + up[-2::-1] + [0.0] + [-v for v in up] + [-v for v in up[-2::-1]]
    return [round(v, 4) for v in values] + [0.0] * 3


def run_probe(settings, sender, link, config_path=None, ask_first=True):
    """--probe-deadzone: send a slow steering staircase and compare with what the world got."""
    print("Deadzone probe: sends steering 0 -> +%.2f -> 0 -> -%.2f -> 0 in %.3f steps "
          "(throttle/brake 0), about %.0f s." % (PROBE_PEAK, PROBE_PEAK, PROBE_STEP,
                                                 len(probe_schedule()) * PROBE_HOLD_S))
    print("Sit in the driver's seat of a car with sim-wheel mode ON and the car parked")
    print("(standing still). The wheel and pedals are not read meanwhile.")
    if ask_first and sys.stdin.isatty():
        ask("Press Enter to start (Ctrl+C to cancel)... ")
    meter = DeadzoneMeter()
    output = CarOutput(sender, settings["shift_min_pulse_ms"] / 1000.0)
    ticker = Ticker(settings["rate_hz"])
    schedule = probe_schedule()
    start = time.perf_counter()
    printed = -1
    received = None
    print("   time    sent    received")
    while True:
        now = time.perf_counter()
        index = int((now - start) / PROBE_HOLD_S)
        if index > printed and printed >= 0:   # end of a step: report its settled value
            got = "%+.3f" % received if received is not None else "  ---  (no log line yet)"
            print("  %5.1fs  %+.3f  %s" % (printed * PROBE_HOLD_S, schedule[printed], got))
        printed = index
        if index >= len(schedule):
            break
        value = schedule[index]
        output.apply(value, 0.0, 0.0, False, False, now)
        meter.note_sent(value, 0.0, now)
        for event in link.poll(now) if link is not None else ():
            if isinstance(event, FfbSample):
                received = event.sx
                meter.note_received(event, now)
        ticker.wait()
    output.zero()
    est = meter.estimate()
    if link is None or not link.lines:
        print("No [LSFFB] lines arrived from the VRChat log, so nothing could be measured.")
        print("Check you are in the car with sim-wheel mode on (log folder: %s)." % (
              settings["vrchat_log_dir"] or default_log_dir()))
        return est
    print("Pairs measured: %d, log latency ~%.0f ms%s." % (
        meter.pairs, meter.latency * 1000, "" if meter.latency_measured else " (assumed)"))
    if est is None or est.d is None:
        print("Not enough steady samples for an estimate.")
        return est
    if est.mode == "none":
        print("VRChat deadzone: none found - no compensation needed.")
    else:
        print("VRChat deadzone: %.3f, %s%s%s." % (
            est.d, "rescales the rest ((|x|-d)/(1-d))" if est.mode == "rescale"
            else "clips (values below it become 0)",
            ", shared with Vertical (radial)" if est.radial else "",
            "" if est.confident else " (uncertain)"))
    if meter.sign_mismatch:
        print("Note: %d samples had the opposite sign - is steering inverted in the world?"
              % meter.sign_mismatch)
    if est.confident and settings["auto_deadzone"] and config_path is not None:
        control = DeadzoneControl(settings, config_path)
        control.follow(est, 1e9)
        if control.save(1e9):
            print("Saved osc_deadzone_compensation = %.3f to %s." % (control.value,
                                                                    Path(config_path).name))
    else:
        print("Suggested osc_deadzone_compensation: %.3f" % (0.0 if est.mode == "none"
                                                             else est.d))
    return est


def open_ffb_device(settings, config_path):
    """Open the SDL haptic device for --ffb-info / --ffb-test (raises FfbError)."""
    hint = None
    try:
        steering = load_config(config_path)["bindings"]["steering"]
        hint = steering["device"] if steering else None
    except (FileNotFoundError, ConfigError, KeyError):
        pass
    return open_haptic(settings, hint)


def run_ffb_info(settings, config_path):
    """--ffb-info: list SDL haptic devices and what the chosen one supports. Plays nothing."""
    try:
        sdl2 = load_sdl2()
    except FfbUnavailable as exc:
        print("Force feedback is not available: %s." % exc)
        print(FFB_INSTALL_HINT)
        return 1
    version = sdl2.SDL_version()
    sdl2.SDL_GetVersion(ctypes.byref(version))
    print("SDL %d.%d.%d" % (version.major, version.minor, version.patch))
    if sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_HAPTIC) != 0:
        print("SDL haptics could not start: %s" % sdl2.SDL_GetError().decode())
        return 1
    names = SdlHaptic.device_names(sdl2)
    sdl2.SDL_QuitSubSystem(sdl2.SDL_INIT_HAPTIC)
    print("Force feedback devices SDL sees (%d):" % len(names))
    for index, name in enumerate(names):
        print("  [%d] %s" % (index, name))
    try:
        device = open_ffb_device(settings, config_path)
    except FfbError as exc:
        print("No device opened: %s" % exc)
        return 1
    try:
        info = device.info()
        print("Using: %s" % info["name"])
        print("  axes: %d, effects at once: %d" % (info["axes"], info["max_effects"]))
        print("  supports: %s" % ", ".join(info["features"]))
        print("  created at level 0 (not played): %s" % ", ".join(info["effects_created"]))
    finally:
        device.close()
    return 0


def run_ffb_test(settings, config_path):
    """--ffb-test: a gentle right/left pull and a short rumble, after the user confirms."""
    if not sys.stdin.isatty():
        print("--ffb-test needs an interactive console (it asks you to hold the wheel first).")
        return 1
    try:
        device = open_ffb_device(settings, config_path)
    except FfbError as exc:
        print("Force feedback not available: %s" % exc)
        return 1
    install_exit_handlers(device.close)
    peak = min(FFB_TEST_LEVEL, settings["ffb_max"])
    sign = -1.0 if settings["ffb_invert"] else 1.0
    print("Force feedback test on %s: %.0f%% pull to the RIGHT, then to the LEFT, then a short "
          "rumble." % (device.name, peak * 100))
    try:
        ask("Hold the wheel with both hands, then press Enter (Ctrl+C to cancel)... ")
        phases = (("pulling RIGHT (clockwise)", peak, 0.0, 1.2), ("centre", 0.0, 0.0, 0.6),
                  ("pulling LEFT (anti-clockwise)", -peak, 0.0, 1.2), ("centre", 0.0, 0.0, 0.6),
                  ("rumble", 0.0, min(peak, settings["ffb_max"]), 1.0))
        for label, force, rumble, seconds in phases:
            print("  " + label)
            start = time.perf_counter()
            while True:
                elapsed = time.perf_counter() - start
                if elapsed >= seconds:
                    break
                ramp = min(1.0, elapsed / 0.2, (seconds - elapsed) / 0.2)   # soft in and out
                device.set_levels(sign * force * ramp, rumble * ramp)
                time.sleep(0.01)
            device.set_levels(0.0, 0.0)
        print("Done. If the wheel pulled LEFT first, set \"ffb_invert\": true in %s."
              % CONFIG_NAME)
    except KeyboardInterrupt:
        print("\nCancelled.")
    finally:
        try:
            device.set_levels(0.0, 0.0)
        except FfbError:
            pass
        device.close()
    return 0


def run_with_sender(settings, body, closers=()):
    """Open the OSC sender, run body(sender), and zero the outputs however it ends.

    closers are extra clean-up functions (e.g. stop force feedback), run on every exit path.
    """
    try:
        sender = OscSender(settings["host"], settings["port"], settings["keepalive_s"])
    except OSError as exc:
        print("Cannot send to %s:%s (%s)." % (settings["host"], settings["port"], exc))
        for closer in closers:
            closer()
        return 1
    install_exit_handlers(*closers, sender.close)
    try:
        sender.zero_all()
        body(sender)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        for closer in closers:
            try:
                closer()
            except Exception as exc:
                print("Clean-up problem: %s" % exc)
        sender.close()
        print("Outputs zeroed (steering, throttle/brake and both shift buttons).")
    return 0


def run_list():
    """--list: print every detected controller with its current raw values."""
    devices = enumerate_devices()
    if not devices:
        print("No game controllers detected. If the wheel is plugged in and powered, check that")
        print("it appears in Windows 'Set up USB game controllers' (Win+R, joy.cpl).")
        return 0
    print("Detected game controllers (%d):" % len(devices))
    for device in devices:
        print("  " + format_raw(device, read_joystick(device.id)))
    return 0


def run_monitor(duration=0.0):
    """--monitor: live raw axes/buttons of every controller, for troubleshooting."""
    ansi = enable_ansi()
    stop_at = time.perf_counter() + duration if duration > 0 else None
    print("Raw controller values (Ctrl+C to stop). Move one control at a time to see what it is.")
    devices, next_scan, drawn, previous = [], 0.0, 0, None
    while stop_at is None or time.perf_counter() < stop_at:
        now = time.perf_counter()
        if now >= next_scan:
            devices, next_scan = enumerate_devices(), now + RETRY_S
        lines = [format_raw(device, read_joystick(device.id)) for device in devices]
        lines = lines or ["No game controller found (looking again every %g s)..." % RETRY_S]
        if ansi:
            width = shutil.get_terminal_size((120, 25)).columns - 1
            block = "".join("\x1b[2K%s\n" % line[:width] for line in lines)
            sys.stdout.write(("\x1b[%dA" % drawn if drawn else "") + block + "\x1b[J")
            sys.stdout.flush()
            drawn = len(lines)
        elif lines != previous:
            print("\n".join(lines))
            previous = lines
        time.sleep(0.05 if ansi else 0.2)
    return 0


def run_selftest():
    """--selftest: round-trip every message through a real UDP socket, then check the maths."""
    failed = []

    def check(label, ok):
        print("  %s  %s" % ("ok  " if ok else "FAIL", label))
        if not ok:
            failed.append(label)

    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    sender = OscSender("127.0.0.1", port, keepalive_s=0.25)

    def receive(timeout=1.0):
        listener.settimeout(timeout)
        try:
            packet = listener.recv(2048)
        except socket.timeout:
            return None
        return osc_decode(packet) + (len(packet),)

    def close_enough(got, address, tag, value):
        return (got is not None and got[:2] == (address, tag) and got[3] % 4 == 0
                and abs(got[2] - value) < 1e-6 and type(got[2]) is type(value))

    print("OSC self-test via UDP 127.0.0.1:%d" % port)
    check("Jump packet bytes are exact OSC 1.0",
          osc_message(OSC_UPSHIFT, 1) == b"/input/Jump\0,i\0\0\0\0\0\x01")
    check("Vertical packet bytes are exact OSC 1.0",
          osc_message(OSC_DRIVE, 1.0) == b"/input/Vertical\0,f\0\0\x3f\x80\0\0")
    check("Horizontal address is padded to 20 bytes", len(osc_string(OSC_STEER)) == 20)
    cases = [(OSC_STEER, -1.0), (OSC_STEER, 0.25), (OSC_STEER, 1.0), (OSC_DRIVE, -0.5),
             (OSC_DRIVE, 0.75), (OSC_DRIVE, 0.0), (OSC_UPSHIFT, 1), (OSC_UPSHIFT, 0),
             (OSC_DOWNSHIFT, 1), (OSC_DOWNSHIFT, 0)]
    for address, value in cases:
        sender.send(address, value)
        tag = ",f" if isinstance(value, float) else ",i"
        check("round trip %s %s %r" % (address, tag, value),
              close_enough(receive(), address, tag, value))

    clock = time.perf_counter()     # update()/apply() take the time as an argument
    sender.update(OSC_STEER, 0.3, clock)
    check("update() sends a new value", close_enough(receive(), OSC_STEER, ",f", 0.3))
    sender.update(OSC_STEER, 0.3, clock + 0.1)
    check("update() stays quiet while unchanged", receive(0.1) is None)
    sender.update(OSC_STEER, 0.3, clock + 0.26)
    check("update() resends as keep-alive after 0.25 s",
          close_enough(receive(), OSC_STEER, ",f", 0.3))

    output = CarOutput(sender, 0.06)
    output.zero()
    for _ in ZERO_VALUES:
        receive()
    clock = time.perf_counter()
    output.apply(0.5, 1.0, 0.25, True, False, clock)
    got = sorted(filter(None, (receive(0.2) for _ in range(4))))
    check("apply() sends steer, throttle - brake and upshift press; unchanged downshift is quiet",
          len(got) == 3 and close_enough(got[0], OSC_STEER, ",f", 0.5)
          and close_enough(got[1], OSC_UPSHIFT, ",i", 1)
          and close_enough(got[2], OSC_DRIVE, ",f", 0.75))
    output.apply(0.5, 1.0, 0.25, False, False, clock + 0.01)
    check("a quick paddle tap is held for the minimum pulse", receive(0.1) is None)
    output.apply(0.5, 1.0, 0.25, False, False, clock + 0.07)
    check("then released with Jump 0", close_enough(receive(), OSC_UPSHIFT, ",i", 0))

    sender.close()
    got = [receive(0.2) for _ in range(2 * len(ZERO_VALUES))]
    zeros = all(g is not None and g[2] == 0 for g in got)
    check("close() sends zeros (twice) for every address",
          zeros and {g[0] for g in got} == {address for address, _zero in ZERO_VALUES})
    sender.send(OSC_STEER, 1.0)
    check("nothing is sent after close()", receive(0.1) is None)
    listener.close()

    plain = dict(DEFAULT_SETTINGS, steering_range_fraction=1.0)
    wheel = {"left": 0, "center": 32767, "right": 65535}
    check("wheel centred at 32767 gives exactly 0", steering_value(32767, wheel, plain) == 0.0)
    check("wheel ends give -1 and +1", steering_value(0, wheel, plain) == -1.0
          and steering_value(65535, wheel, plain) == 1.0)
    check("default range 0.5 reaches full lock at half travel",
          steering_value(49151, wheel, DEFAULT_SETTINGS) == 1.0
          and abs(steering_value(40959, wheel, DEFAULT_SETTINGS) - 0.5) < 1e-3)
    check("reversed wheel axis and invert flag",
          steering_value(0, {"left": 65535, "center": 32767, "right": 0}, plain) == 1.0
          and steering_value(0, wheel, dict(plain, invert_steering=True)) == 1.0)
    check("pedal resting at max (inverted) maps to 0..1",
          pedal_value(65535, {"rest": 65535, "pressed": 0}, 0.0) == 0.0
          and pedal_value(0, {"rest": 65535, "pressed": 0}, 0.0) == 1.0)
    half = {"rest": 32767, "pressed": 65535}
    check("half-range pedal axis maps to 0..1 and ignores the other half",
          pedal_value(32767, half, 0.0) == 0.0 and pedal_value(65535, half, 0.0) == 1.0
          and pedal_value(0, half, 0.0) == 0.0)
    check("pedal deadzone and gamma",
          pedal_value(1000, {"rest": 0, "pressed": 65535}, 0.02) == 0.0
          and abs(pedal_value(32768, {"rest": 0, "pressed": 65535}, 0.0, 2.0) - 0.25) < 1e-3)
    check("joystick structures have the sizes winmm expects",
          ctypes.sizeof(JOYCAPSW) == 728 and ctypes.sizeof(JOYINFOEX) == 52)
    check("downshift is left-hand Use: exact /input/UseLeft packet",
          osc_message(OSC_DOWNSHIFT, 1) == b"/input/UseLeft\0\0,i\0\0\0\0\0\x01"
          and (OSC_DOWNSHIFT, 0) in ZERO_VALUES)

    print("Deadzone compensation")
    check("compensation 0 leaves steering untouched",
          all(compensate(x, 0.0) == x for x in (-1.0, -0.3, 0.0, 0.001, 0.5)))
    check("centre stays exactly 0 (|x| <= 0.002)",
          compensate(0.0, 0.1) == 0.0 and compensate(0.002, 0.1) == 0.0
          and compensate(-0.0015, 0.1) == 0.0 and compensate_vector(0.0, 0.0, 0.1) == (0.0, 0.0))
    check("c = 0.1: 0.5 -> 0.55, 0.01 -> 0.109, -1 -> -1",
          abs(compensate(0.5, 0.1) - 0.55) < 1e-12 and abs(compensate(0.01, 0.1) - 0.109) < 1e-12
          and compensate(-1.0, 0.1) == -1.0)
    grid = [i / 400.0 for i in range(-400, 401) if abs(i / 400.0) > COMP_EPSILON]
    check("a rescaling VRChat deadzone 0.1 is undone exactly by c = 0.1",
          max(abs(vrchat_model(compensate(x, 0.1), 0.1, "rescale") - x) for x in grid) < 1e-9)
    clipped = [vrchat_model(compensate(x, 0.1), 0.1, "clip") for x in grid]
    check("a clipping deadzone 0.1 leaves no dead band and stays monotonic",
          all(v != 0.0 for v in clipped) and all(b > a for a, b in zip(clipped, clipped[1:])))

    def radial_model(h, v, d):
        length = math.hypot(h, v)
        if length <= d:
            return 0.0, 0.0
        scale = (length - d) / ((1.0 - d) * length)
        return h * scale, v * scale

    pairs = [(h / 10.0, v / 10.0) for h in range(-7, 8) for v in range(-7, 8) if h or v]
    check("radial deadzone 0.15 undone by the vector form",
          max(max(abs(a - h), abs(b - v)) for h, v in pairs
              for a, b in [radial_model(*compensate_vector(h, v, 0.15), 0.15)]) < 1e-9)

    print("[LSFFB] log lines")
    line = "2026.11.16 20:15:42 Debug      -  [LSFFB] 1 42 -250 1000 1234 -100 500 5"
    check("a full line parses to torque/rumble/speed/sx/sy/surface",
          parse_ffb_line(line) == FfbSample(42, -0.25, 1.0, 12.34, -0.1, 0.5, 5))
    check("bytes input and extra trailing fields are fine",
          parse_ffb_line(line.encode() + b" 7 8\r") == FfbSample(42, -0.25, 1.0, 12.34, -0.1, 0.5, 5))
    check("'[LSFFB] 0' means stop",
          parse_ffb_line("2026.11.16 20:15:43 Debug      -  [LSFFB] 0") == FFB_STOP)
    check("lines without the token are ignored",
          parse_ffb_line("2026.11.16 20:15:43 Log        -  [Behaviour] OnPlayerJoined") is None)
    check("short, non-numeric, empty and unknown-version lines are rejected",
          all(parse_ffb_line(bad) == FFB_BAD for bad in (
              "[LSFFB] 1 2 3", "[LSFFB] 1 a b c d e f g", "[LSFFB]", "[LSFFB] 2 1 0 0 0 0 0 0",
              "[LSFFB] 1 5 10.5 0 0 0 0 0")))
    out_of_range = parse_ffb_line("[LSFFB] 1 1000000 5000 -3 0 2000 -2000 0")
    check("values are clamped and seq wraps at 1,000,000",
          out_of_range == FfbSample(0, 1.0, 0.0, 0.0, 1.0, -1.0, 0))

    print("Deadzone measurement (simulated VRChat, 80 ms log latency)")

    def simulate(meter, d, mode, comp=0.0, vertical=0.0, latency=0.08, radial=False):
        sim_now = meter.history[-1][0] + 1.0 if meter.history else 0.0   # time goes on
        next_line, seq = sim_now, 0
        pending = deque()
        for x in probe_schedule():
            for _ in range(int(PROBE_HOLD_S * 120)):
                if vertical:
                    h, v = compensate_vector(x, vertical, comp) if radial else (
                        compensate(x, comp), vertical)
                else:
                    h, v = compensate(x, comp), 0.0
                h, v = round(h, 4), round(v, 4)
                meter.note_sent(h, v, sim_now)
                if sim_now >= next_line:          # the world logs at 30 Hz
                    next_line += 1.0 / 30
                    seq += 1
                    if radial:
                        got = radial_model(h, v, d)[0]
                    else:
                        got = vrchat_model(h, d, mode)
                    pending.append((sim_now + latency, FfbSample(
                        seq, 0.0, 0.0, 0.0, round(got * 1000) / 1000.0, v, 0)))
                while pending and pending[0][0] <= sim_now:
                    meter.note_received(pending.popleft()[1], sim_now)
                sim_now += 1.0 / 120
        return meter.estimate()

    meter = DeadzoneMeter()
    est = simulate(meter, 0.1, "rescale")
    check("rescaling d = 0.10 measured as %s, latency %.0f ms" % (
          describe_estimate(est), meter.latency * 1000),
          est.mode == "rescale" and abs(est.d - 0.1) < 0.006 and est.confident
          and not est.radial and 0.075 <= meter.latency <= 0.13)
    est = simulate(DeadzoneMeter(), 0.1, "rescale", comp=0.1)
    check("still measured right while compensating (%s)" % describe_estimate(est),
          est.mode == "rescale" and abs(est.d - 0.1) < 0.006 and est.confident)
    est = simulate(DeadzoneMeter(), 0.08, "clip")
    check("clipping d = 0.08 measured as %s" % describe_estimate(est),
          est.mode == "clip" and abs(est.d - 0.08) <= 0.011 and est.confident)
    est = simulate(DeadzoneMeter(), 0.0, "rescale")
    check("no deadzone measured as %s" % describe_estimate(est),
          est.mode == "none" and est.d == 0.0 and est.confident)
    meter = DeadzoneMeter()
    simulate(meter, 0.1, "rescale", radial=True)
    est = simulate(meter, 0.1, "rescale", vertical=0.5, radial=True)
    check("a radial (shared with Vertical) deadzone is recognised (%s)" % describe_estimate(est),
          est.radial and abs(est.d - 0.1) < 0.006)
    meter = DeadzoneMeter()
    simulate(meter, 0.1, "rescale")
    est = simulate(meter, 0.1, "rescale", vertical=0.5)
    check("a per-axis deadzone is not mistaken for radial", not est.radial)
    control = DeadzoneControl(dict(DEFAULT_SETTINGS))
    control.follow(DeadzoneEstimate(0.1012, "rescale", False, True, 20, 1.11), 0.0)
    ok = abs(control.value - 0.1) < 1e-9 and control.source == "measured"
    control.key("]", 1.0)
    ok = ok and abs(control.value - 0.11) < 1e-9 and not control.auto
    control.follow(DeadzoneEstimate(0.2, "rescale", False, True, 20, 1.25), 2.0)
    ok = ok and abs(control.value - 0.11) < 1e-9
    control.key("[", 3.0)
    control.key("[", 3.0)
    ok = ok and abs(control.value - 0.09) < 1e-9
    control.key("0", 4.0)
    check("auto adopts a measurement; [ ] 0 hotkeys adjust and pause auto",
          ok and control.value == 0.0)

    print("Force feedback (recording stub, simulated time)")
    sim = [0.0]

    def run_ffb(settings, torque, rumble, seconds, stop_after=None, silent_after=None):
        ffb = ForceFeedback(settings, lambda s, h: RecordingHaptic(clock=lambda: sim[0]))
        sim[0] = 0.0
        ffb.start(0.0)
        next_line = 0.0
        while sim[0] < seconds:
            now = sim[0]
            sending = silent_after is None or now < silent_after
            if stop_after is not None and now >= stop_after:
                if now - stop_after < 1 / 120:
                    ffb.on_event(FFB_STOP, now)
            elif sending and now >= next_line:
                next_line += 1.0 / 30
                ffb.on_event(FfbSample(1, torque, rumble, 10.0, 0.0, 0.0, 0), now)
            ffb.tick(now)
            sim[0] += 1.0 / 120
        return ffb

    def zero_by(log, after):
        """Time the force and rumble were both back at 0 after time 'after' (None if never)."""
        level_then = [entry for entry in log if entry[0] <= after]
        if not level_then or level_then[-1][1:] == (0.0, 0.0):
            return None
        return next((t for t, f, r in log if t > after and f == 0.0 and r == 0.0), None)

    base = dict(DEFAULT_SETTINGS)
    ffb = run_ffb(base, 0.6, 0.5, 0.5)
    check("torque 0.6 x gain 0.5 -> force %.3f, rumble 0.5 x 0.3 -> %.3f" % (
          ffb.level, ffb.rumble), abs(ffb.level - 0.3) < 0.005 and abs(ffb.rumble - 0.15) < 0.005
          and ffb.state == "active")
    ffb = run_ffb(dict(base, ffb_invert=True), 0.6, 0.0, 0.5)
    check("ffb_invert flips the force (%.3f)" % ffb.level, abs(ffb.level + 0.3) < 0.005)
    ffb = run_ffb(dict(base, ffb_gain=1.0, ffb_max=0.8), 1.0, 1.0, 0.5)
    peak = max(max(abs(f) + r for _t, f, r in ffb.device.log), 0.0)
    check("ffb_max caps force + rumble at 0.8 (peak %.3f)" % peak, peak <= 0.8 + 1e-9)
    ffb = run_ffb(dict(base, ffb_gain=1.0), 0.8, 1.0, 1.0, stop_after=0.5)
    when = zero_by(ffb.device.log, 0.5)
    check("'[LSFFB] 0' fades to 0 within 100 ms (%s)" % (
          "%.0f ms" % ((when - 0.5) * 1000) if when else "never"),
          when is not None and when - 0.5 <= 0.1 + 1e-6)
    ffb = run_ffb(dict(base, ffb_gain=1.0), -0.8, 0.5, 1.2, silent_after=0.5)
    last_line = max(k / 30.0 for k in range(16) if k / 30.0 < 0.5)
    when = zero_by(ffb.device.log, last_line + FFB_TIMEOUT_S)
    check("silence: force held until 0.25 s after the last line, 0 within 0.1 s after that",
          when is not None and when - (last_line + FFB_TIMEOUT_S) <= 0.1 + 1e-6
          and all(f != 0.0 for t, f, r in ffb.device.log
                  if 0.1 < t <= last_line + FFB_TIMEOUT_S - 1e-6))
    print("Tyre weight and road grain")

    def run_feel(rim_at, speed, seconds, stop_after=None, can_friction=True, **changes):
        stub = []

        def open_stub(_s, _h):
            stub.append(RecordingHaptic(clock=lambda: sim[0]))
            stub[0].can_friction = can_friction
            return stub[0]
        feel = ForceFeedback(dict(DEFAULT_SETTINGS, **changes), open_stub)
        sim[0] = 0.0
        feel.start(0.0)
        for k in range(int(seconds * 240)):
            sim[0] = k / 240.0
            if stop_after is not None and sim[0] >= stop_after:
                feel.on_event(FFB_STOP, sim[0])
            elif k % 10 == 0:
                feel.on_event(FfbSample(1, 0.0, 0.0, speed, 0.0, 0.0, 0), sim[0])
            feel.note_rim(rim_at(sim[0]), sim[0])
            feel.tick(sim[0])
        return feel

    f4 = run_feel(lambda t: 20.0, 0.0, 2.0)
    check("parked, rim still: no force at all, only the wheelbase's friction (%.2f)" % f4.friction,
          all(f == 0.0 for _t, f, _r in f4.device.log) and f4.friction > 0.05)
    f4 = run_feel(lambda t: 60.0 * t, 0.0, 2.0)
    f5 = run_feel(lambda t: -60.0 * t, 0.0, 2.0)
    check("parked, rim turned right / left: the tyres push back (%.3f / %+.3f)" % (f4.feel, f5.feel),
          f4.feel < -0.01 and f5.feel > 0.01)
    f4 = run_feel(lambda t: -60.0 * t, 0.0, 2.0, can_friction=False, ffb_invert=True)
    check("a wheel without friction gets a drag from the app, ffb_invert turns it (%.3f)" % f4.feel,
          f4.feel < -0.03 and f4.friction == 0.0)
    f4 = run_feel(lambda t: 0.0, 15.0, 2.0)
    forces = [f for _t, f, _r in f4.device.log]
    check("rolling at 54 km/h: grain both ways, friction gone (%.3f .. %.3f)" % (min(forces), max(forces)),
          min(forces) < -0.005 and max(forces) > 0.005 and max(map(abs, forces)) <= 0.04 and f4.friction == 0.0)
    f4 = run_feel(lambda t: 60.0 * t, 1.0, 2.0, stop_after=1.0)
    check("out of the car: force and friction are gone", f4.device.log[-1][1] == 0.0
          and f4.device.friction_log[-1][1] == 0.0)
    f4 = run_feel(lambda t: 200.0 * math.sin(9.0 * t), 15.0, 2.0, ffb_gain=1.0, ffb_max=0.02,
                  ffb_tyre_weight=1.0, ffb_road_grain=1.0)
    check("the force cap also holds for the tyre feel", max(abs(f) for _t, f, _r in f4.device.log) <= 0.02 + 1e-9)
    f4 = run_feel(lambda t: 60.0 * t, 3.0, 2.0, ffb_tyre_weight=0.0, ffb_road_grain=0.0)
    check("both sliders at 0: nothing added", all(f == 0.0 for _t, f, _r in f4.device.log) and f4.friction == 0.0)
    wheel_cfg = {"bindings": {"steering": {"left": 0, "center": 32767, "right": 65535}}, "ffb_wheel_degrees": 900.0}
    check("rim angle from the axis: -450 / 0 / +450", [round(rim_degrees(wheel_cfg, x)) for x in (0, 32767, 65535)]
          == [-450, 0, 450])
    # settings window behaviour (all live through the shared settings dict)
    f2 = run_ffb(dict(base, ffb_gain=0.5, ffb_min_force=0.2), 0.1, 0.0, 0.6)
    check("minimum force lifts a small torque: 0.1 x 0.5 -> %.3f (expect 0.2 + 0.8 x 0.05 = 0.24)" % f2.level,
          abs(f2.level - 0.24) < 0.005)
    f2 = run_ffb(dict(base, ffb_gain=1.0, ffb_smoothing_ms=0.0), 0.5, 0.0, 0.3)
    check("smoothing 0 ms still reaches the target (%.3f)" % f2.level, abs(f2.level - 0.5) < 0.005)
    live = dict(base, ffb_gain=1.0)
    f2 = run_ffb(live, 0.5, 0.0, 0.3)
    live["ffb_enabled"] = False
    f2.tick(sim[0])
    check("switching force feedback off live sends 0 at once", f2.device.log[-1][1:] == (0.0, 0.0)
          and f2.level == 0.0)
    live["ffb_enabled"] = True
    f3 = ForceFeedback(dict(base), lambda s, h: RecordingHaptic(clock=lambda: sim[0]))
    f3.start(0.0)
    msg = f3.test_nudge(0.0)
    levels = []
    for k in range(int(1.3 * 120)):
        f3.tick(k / 120.0)
        levels.append(f3.level)
    check("test nudge pushes one way then the other, then stops (%s)" % msg.split(":")[0],
          max(levels) > 0.05 and min(levels) < -0.05 and levels.index(max(levels)) < levels.index(min(levels))
          and f3.test_until is None)
    device = ffb.device
    ffb.close()
    check("close() leaves 0 force and closes the device",
          device.closed and device.log[-1][1:] == (0.0, 0.0) and ffb.device is None)
    names = ["Xbox Controller", "MOZA R9 Base", "Simagic Zeus Formula Steering Wheel"]
    check("FFB device choice: MOZA by name, override by text, never a random device",
          choose_haptic(names) == 1 and choose_haptic(names, "simagic") == 2
          and choose_haptic(names, "fanatec") is None and choose_haptic(["Xbox Controller"]) is None
          and choose_haptic(names, "", {"name": "MOZA R9 Base"}) == 1)
    g29 = {"name": "Logitech G29 Driving Force Racing Wheel USB", "vid": LOGITECH_VENDOR_ID, "pid": 0xC24F, "id": 0}
    fresh_user = dict(base, ffb_enabled=True, bindings={"steering": None})

    def g29_only(_settings, hint):
        if choose_haptic([g29["name"]], "", hint) is None:
            raise FfbError("no match")
        opened.append(hint["name"])
        return RecordingHaptic(clock=lambda: sim[0])
    opened = []
    late = ForceFeedback(fresh_user, g29_only)
    late.start(0.0)
    before = late.device
    fresh_user["bindings"]["steering"] = {"device": g29}
    late.retry(1.0)
    first = late.device
    late.retry(2.0)
    check("a wheel bound after start-up gets force feedback without a restart",
          before is None and first is not None and late.device is first and len(opened) == 1)
    fresh_user["bindings"]["steering"] = {"device": dict(g29, pid=0xC266)}
    late.retry(3.0)
    check("steering moved to another wheel: the old device is closed and the new one opened",
          first.closed and late.device is not None and late.device is not first)
    check("only racing wheel: picked when alone, never a gamepad, never a guess between two",
          only_wheel(["Xbox Controller", g29["name"]]) == 1 and only_wheel(["Xbox Controller"]) is None
          and only_wheel([g29["name"], "Simagic Alpha"]) is None)
    for label, accepts in (("takes everything (Moza)", lambda d, n: True),
                           ("refuses endless effects", lambda d, n: n != 0xFFFFFFFF),
                           ("only takes the steering axis", lambda d, n: d == 3 and n != 0xFFFFFFFF),
                           ("refuses everything", lambda d, n: False)):
        fake = FakeWheelSdl(accepts)
        wheel = SdlHaptic.__new__(SdlHaptic)
        wheel.sdl, wheel.name, wheel.haptic, wheel.lock = fake, "fake G29", 1, threading.Lock()
        wheel.effects, wheel.running, wheel.started, wheel.shapes, wheel.sent = {}, set(), {}, {}, {}
        wheel.rumble_ms, wheel.engine_ms, wheel.engine_ms_at = 33, 40, 0.0
        try:
            for kind in ("force", "rumble"):
                wheel.effects[kind] = wheel._new_effect(kind)
            wheel.set_levels(0.5, 0.2)
            starts = len(fake.runs)
            wheel.set_levels(0.5, 0.2)
            same = len(fake.runs) == starts
            for k in wheel.started:
                wheel.started[k] -= 20.0             # 20 s later, level unchanged
            wheel.set_levels(0.5, 0.2)
            right = fake.force[1] * (1 if fake.force[0] == 3 else fake.force[2])      # < 0: comes from the left
            finite = wheel.shapes["force"][1]
            ok = same and right < 0 and len(fake.runs) == starts + (2 if finite else 0)
            ok = ok and (wheel.shapes["force"] == EFFECT_SHAPES[0]) == label.startswith("takes everything")
        except FfbError as exc:
            ok = label == "refuses everything" and "refuses the force effect" in str(exc)
        check("a wheel whose driver %s" % label, ok)

    class Wire:
        """Stands in for the USB connection and remembers the commands."""
        def __init__(self, path=None):
            self.path, self.sent, self.closed, self.broken = path, [], False, False
            wires.append(self)

        def write(self, command):
            if self.broken:
                raise FfbError("unplugged")
            self.sent.append(command)

        def close(self):
            self.closed = True

    def refused(_settings, _hint):
        raise FfbError("refuses the force effect")
    wires, t = [], [0.0]
    check("G29 direct: force bytes (right below 0x80, left above, 0 = let go)",
          logi_force(1.0) == bytes((0x11, 8, 1, 0x80, 0, 0, 0)) and logi_force(-1.0)[2] == 0xFF
          and logi_force(0.0) == LOGI_STOP and logi_force(9.0) == logi_force(1.0) and 0 < logi_force(0.5)[2] < 0x80)
    direct = LogitechDirect({"ffb_rumble_hz": 30.0}, Wire(), clock=lambda: t[0], thread=False)

    def play(seconds, **levels):
        start = len(direct.writer.sent)
        for _ in range(int(seconds / 0.004)):
            t[0] += 0.004
            if levels:
                direct.set_levels(**levels)
            direct.step()
        return [0x80 if c == LOGI_STOP else c[2] for c in direct.writer.sent[start:]]
    steady = play(0.5, force=0.5, rumble=0.0)
    shaken = play(1.0, force=0.0, rumble=0.3)
    turns = sum(1 for a, b_ in zip(shaken, shaken[1:]) if (a < 0x80) != (b_ < 0x80) and a != 0x80)
    dropped = play(0.5)
    check("G29 direct: a steady force is sent once, a 30 Hz rumble swings both ways, silence lets the rim go",
          len(steady) == 1 and max(shaken) <= 0x80 + 39 and min(shaken) >= 0x80 - 39 and max(shaken) > 0x80 + 30
          and min(shaken) < 0x80 - 30 and 40 <= turns <= 62 and dropped[-1] == 0x80)
    direct.close()
    check("G29 direct: closing lets the rim go and releases the wheel",
          direct.writer.sent[-1] == LOGI_STOP and direct.writer.closed)
    base_ffb = dict(base, ffb_device_name="")
    normal_dev = open_haptic(base_ffb, g29, lambda s_, h: "normal", lambda v, p: ["x"], Wire)
    backup = open_haptic(base_ffb, g29, refused, lambda v, p: ["x"], Wire)
    backup.set_levels(0.4, 0.0)
    time.sleep(0.1)
    live = backup.writer.sent[-1]
    backup.writer.broken = True
    backup.set_levels(-0.4, 0.0)
    time.sleep(0.1)
    try:
        backup.set_levels(0.1, 0.0)
        lost = False
    except FfbError:
        lost = True
    backup.close()
    said = []
    for hint_, paths_ in ((dict(g29, vid=MOZA_VENDOR_ID), ["x"]), (g29, [])):
        try:
            open_haptic(base_ffb, hint_, refused, lambda v, p, q=paths_: q, Wire)
        except FfbError as exc:
            said.append(str(exc))
    check("G29 direct: only when Windows refuses the wheel, only for a G29, and it notices an unplugged wheel",
          normal_dev == "normal" and live == logi_force(0.4) and lost and len(said) == 2
          and said[0] == "refuses the force effect" and "G HUB" in said[1])
    check("G29 direct: looking for a wheel that is not there finds nothing", hid_paths(LOGITECH_VENDOR_ID, 0x0001) == [])
    check("the message says what to do", "G HUB" in no_device_text([], [], g29)
          and "Controls tab" in no_device_text([g29["name"]], [], None)
          and "close other" in no_device_text([g29["name"]], ["x"], g29))

    print("Log follower (temporary folder)")
    with tempfile.TemporaryDirectory() as folder:
        first = Path(folder) / "output_log_2026-11-16_10-00-00.txt"
        first.write_bytes(b"2026.11.16 10:00:00 Log -  [LSFFB] 1 1 0 0 0 0 0 0\n")
        follower = LogFollower(folder, scan_s=1.0)
        got = follower.poll(0.0)
        with open(first, "ab") as handle:
            handle.write(b"2026.11.16 10:00:01 Log -  [Behaviour] noise\n"
                         b"2026.11.16 10:00:01 Log -  [LSFFB] 1 2 100 0 0 0 0 0\n"
                         b"2026.11.16 10:00:01 Log -  [LSFFB] 1 3 2")
        got += follower.poll(0.1)
        with open(first, "ab") as handle:
            handle.write(b"00 0 0 0 0 0\n")
        got += follower.poll(0.2)
        second = Path(folder) / "output_log_2026-11-16_11-00-00.txt"
        second.write_bytes(b"2026.11.16 11:00:00 Log -  [LSFFB] 1 9 -300 0 0 0 0 0\n")
        future = time.time() + 5
        os.utime(second, (future, future))
        got += follower.poll(1.5)
        follower.close()
        seqs = [parse_ffb_line(text).seq for text in got]
        check("old lines skipped, partial line joined, newer file followed: seq %s" % seqs,
              seqs == [2, 3, 9] and follower.switches == 1 and follower.path == second)

    print("Seat gate (wheel inputs only while sitting in a car)")
    check("[LSSEAT] lines parse: 1 = in, 0 = out, others ignored or bad",
          parse_seat_line("2026.11.30 20:00:00 Debug -  [LSSEAT] 1 Car_1") is True
          and parse_seat_line("[LSSEAT] 0") is False and parse_seat_line("[LSFFB] 0") is None
          and parse_seat_line("[LSSEAT]") == FFB_BAD and parse_seat_line("[LSSEAT] 7") == FFB_BAD)

    class FakeFollower:
        def __init__(self):
            self.queue = []
            self.path = None

        def poll(self, now):
            lines, self.queue = self.queue, []
            return lines

    class FakeOutput:
        def __init__(self):
            self.applied = 0
            self.zeros = 0

        def apply(self, *args, **kwargs):
            self.applied += 1

        def zero(self):
            self.zeros += 1

    fol = FakeFollower()
    gate_link = WorldLink(fol)
    gate = Extras(dict(DEFAULT_SETTINGS), None, gate_link, None)
    out = FakeOutput()
    pressed = (0.5, 0.8, 0.0, False, False)
    send_controls(pressed, out, gate, 0.0)
    off_at_start = out.applied == 0 and out.zeros == 1
    fol.queue.append("[LSSEAT] 1 Car_1")
    send_controls(pressed, out, gate, 0.1)          # this tick reads the line
    send_controls(pressed, out, gate, 0.2)
    on_when_seated = out.applied == 1
    fol.queue.append("[LSFFB] 1 5 0 0 0 0 0 0")
    send_controls(pressed, out, gate, 1.0)
    ffb_line_kept = gate_link.lines == 1 and out.applied == 2
    fol.queue.append("[LSSEAT] 0")
    send_controls(pressed, out, gate, 1.1)
    send_controls(pressed, out, gate, 1.2)
    off_after_exit = out.applied == 3 and out.zeros == 2
    fol.queue.append("[LSSEAT] 1 Car_1")
    send_controls(pressed, out, gate, 2.0)
    send_controls(pressed, out, gate, 2.1)
    send_controls(pressed, out, gate, 2.0 + SEAT_TIMEOUT_S + 0.5)
    stale_closes = out.applied == 4 and out.zeros == 3
    check("seat gate: off at start, on when seated, off after exit and when the world goes quiet "
          "(%d sends, %d releases)" % (out.applied, out.zeros),
          off_at_start and on_when_seated and ffb_line_kept and off_after_exit and stale_closes)
    always = Extras(dict(DEFAULT_SETTINGS, seat_gate=False), None, WorldLink(FakeFollower()), None)
    out2 = FakeOutput()
    send_controls(pressed, out2, always, 0.0)
    check("seat gate off (--no-seat-gate): inputs always sent", out2.applied == 1 and out2.zeros == 0)

    print("Engine and brake lock-up vibration")
    full = parse_ffb_line("[LSFFB] 1 7 100 200 3000 0 500 0 8000 8600 750 400")
    check("engine and lock fields parse (rpm, redline, throttle, lock)",
          full.rpm == 8000.0 and full.redline == 8600.0 and abs(full.throttle - 0.75) < 1e-9
          and abs(full.lock - 0.4) < 1e-9)
    old = parse_ffb_line("[LSFFB] 1 7 100 200 3000 0 500 0")
    check("an older world's line has no engine / lock-up", old.rpm == 0.0 and old.lock == 0.0
          and engine_vibration(old, 0.1) == (0.0, None))
    amp_idle, hz_idle = engine_vibration(FfbSample(1, 0, 0, 0, 0, 0, 0, 1600.0, 8600.0, 0.0), 0.1, 60.0)
    amp_full, hz_full = engine_vibration(FfbSample(1, 0, 0, 0, 0, 0, 0, 8600.0, 8600.0, 1.0), 0.1, 60.0)
    check("engine at 60 Hz pitch: %.0f Hz / %.3f idling, %.0f Hz / %.3f flat out" % (
          hz_idle, amp_idle, hz_full, amp_full),
          abs(hz_idle - 60.0 * 1600 / 8600) < 0.01 and abs(hz_full - 60.0) < 0.01
          and ENGINE_FLOOR < amp_idle < amp_full <= ENGINE_FLOOR + (1 - ENGINE_FLOOR) * 0.1 + 1e-9)
    low, _hz = engine_vibration(FfbSample(1, 0, 0, 0, 0, 0, 0, 1600.0, 8600.0, 0.0), 0.01, 60.0)
    amps = [engine_vibration(FfbSample(1, 0, 0, 0, 0, 0, 0, 1600.0, 8600.0, 0.0), g / 100.0, 60.0)[0]
            for g in range(0, 21)]
    check("1 %% engine vibration is faint (%.3f), 5 %% %.3f, 10 %% %.3f, rising smoothly" % (
          low, amps[5], amps[10]),
          0.0 < low < 0.02 and amps[10] > ENGINE_FLOOR
          and all(b > a and b - a < 0.02 for a, b in zip(amps, amps[1:])))
    shake = dict(DEFAULT_SETTINGS, ffb_engine_gain=0.1, ffb_lock_gain=0.5, ffb_rumble_gain=0.0)
    ffb = ForceFeedback(shake, lambda s_, h: RecordingHaptic(clock=lambda: sim[0]))
    sim[0] = 0.0
    ffb.start(0.0)
    for k in range(120):
        sim[0] = k / 120.0
        ffb.on_event(FfbSample(1, 0.0, 0.0, 20.0, 0.0, 0.0, 0, 5000.0, 8600.0, 1.0, 1.0 if k >= 60 else 0.0),
                     sim[0])
        ffb.tick(sim[0])
    last = ffb.device.extra_log[-1]
    check("engine vibration plays and follows the revs (%.3f at %.1f Hz)" % (last[1], last[2]),
          last[1] > 0.05 and abs(last[2] - 60.0 * 5000 / 8600) < 0.01)
    check("brake lock-up plays at its gain (%.3f)" % last[3], abs(last[3] - 0.5) < 0.01)
    cap_ok = all(abs(f) + r_ + e[1] + e[3] <= shake["ffb_max"] + 1e-9
                 for (_t, f, r_), e in zip(ffb.device.log, ffb.device.extra_log))
    check("force + rumble + engine + lock-up stay under ffb_max", cap_ok)

    print("Gear shift kick")
    check("the shift count parses (13th field, older lines: -1)",
          parse_ffb_line("[LSFFB] 1 7 0 0 3000 0 0 0 5000 8600 500 0 1234").shifts == 234
          and parse_ffb_line("[LSFFB] 1 7 0 0 3000 0 0 0 5000 8600 500 0").shifts == -1)
    kick_set = dict(DEFAULT_SETTINGS, ffb_shift_gain=0.3, ffb_rumble_gain=0.0, ffb_engine_gain=0.0,
                    ffb_lock_gain=0.0, ffb_smoothing_ms=0.0)
    ffb = ForceFeedback(kick_set, lambda s_, h: RecordingHaptic(clock=lambda: sim[0]))
    ffb.start(0.0)

    def drive_shifts(counts, t0, rate=120.0):
        forces = []
        for k, c in enumerate(counts):
            sim[0] = t0 + k / rate
            ffb.on_event(FfbSample(1, 0.0, 0.0, 20.0, 0.0, 0.0, 0, 5000.0, 8600.0, 1.0, 0.0, c), sim[0])
            ffb.tick(sim[0])
            forces.append(ffb.device.log[-1][1])
            buzz.append(ffb.device.extra_log[-1][3])
        return forces

    buzz = []

    first = drive_shifts([5] * 30, 0.0)
    check("no kick when the stream starts (entering a car)", max(abs(f) for f in first) < 1e-9)
    check("no buzz either", max(buzz) < 1e-9)
    del buzz[:]
    kicked = drive_shifts([5] * 5 + [6] * 30, 1.0)
    check("a gear change never pushes the rim (force stays %.2f)" % max(abs(f) for f in kicked),
          max(abs(f) for f in kicked) < 1e-9)
    check("it plays a buzz burst instead (%.2f fading to %.2f), then nothing" % (
          max(buzz), min(b for b in buzz if b > 0)),
          abs(max(buzz) - 0.3) < 1e-9 and 0.14 < min(b for b in buzz if b > 0) < 0.3 and buzz[-1] < 1e-9)
    check("the burst lasts about %d ms" % (SHIFT_KICK_S * 1000),
          sum(1 for b in buzz if b > 1e-9) in (14, 15))
    sim[0] = 5.0
    ffb.tick(sim[0])                                    # stream went stale
    late = drive_shifts([9] * 10, 6.0)
    check("no kick for a count change across a gap (another car / re-entering)",
          max(abs(f) for f in late) < 1e-9 and ffb.kick_at is None)
    old_kick = ForceFeedback(kick_set, lambda s_, h: RecordingHaptic(clock=lambda: sim[0]))
    old_kick.start(0.0)
    sim[0] = 7.0
    old_kick.on_event(parse_ffb_line("[LSFFB] 1 7 0 0 3000 0 0 0 5000 8600 500 0"), sim[0])
    old_kick.tick(sim[0])
    check("an older world without the count never kicks", old_kick.kick_at is None)

    print("Clutch paddles")
    paddle = {"device": {"name": "W", "vid": 1, "pid": 2, "id": 0}, "axis": "Y", "rest": 0, "pressed": 65535}
    clutch_cfg = {"bindings": {"clutch": paddle, "clutch2": None}}
    half = lambda v: {0: JoyState((0, v, 0, 0, 0, 0), 0, JOY_POV_CENTERED)}
    check("a clutch paddle past halfway is clutch in, below it is out",
          clutch_pressed(clutch_cfg, {"clutch": 0}, half(40000))
          and not clutch_pressed(clutch_cfg, {"clutch": 0}, half(20000)))
    check("clutch paddles are optional axes (bindings checked like pedals)",
          check_binding("clutch", paddle)["axis"] == "Y" and "clutch" in CONTROLS and "clutch2" in CONTROLS)

    print("Wheel-button commands")
    check("buttons above 32 and hats have names", button_name(37) == "button 37"
          and button_name(HAT_BUTTON_BASE + 1) == "hat 1 up" and button_name(HAT_BUTTON_BASE + 7) == "hat 2 down")
    up, right, upright = pov_buttons(0), pov_buttons(9000), pov_buttons(4500)
    check("winmm POV hat -> hat buttons (up, right, both on the diagonal, none centred)",
          up == 1 << HAT_BUTTON_BASE and right == 1 << (HAT_BUTTON_BASE + 1) and upright == up | right
          and pov_buttons(JOY_POV_CENTERED) == 0)
    check("a hat or button 120 binding is accepted",
          check_binding("abs", {"device": {"name": "W", "vid": 1, "pid": 2}, "button": HAT_BUTTON_BASE + 3})
          ["button"] == HAT_BUTTON_BASE + 3 and
          check_binding("abs", {"device": {"name": "W", "vid": 1, "pid": 2}, "button": 120})["button"] == 120)
    check("command 1 = start, 1, 1; command 22 = start, 4, 4",
          command_frames(1) == [7, 0, 1, 0, 1, 0] and command_frames(22) == [7, 0, 4, 0, 4, 0])
    check("ABS + / - are commands 25 and 26 and repeat while held",
          [COMMAND_BY_KEY[k][2:] for k in ("abs_up", "abs_down")] == [(25, True), (26, True)])
    check("brake migration + / - are commands 29 and 30 and repeat while held",
          [COMMAND_BY_KEY[k][2:] for k in ("migration_up", "migration_down")] == [(29, True), (30, True)])
    check("every command fits the world's decoder (symbols 1..6, numbers 1..36, all different)",
          all(1 <= f <= 6 for c in COMMANDS for f in command_frames(c[2])[2::2])
          and len({c[2] for c in COMMANDS}) == len(COMMANDS) and max(c[2] for c in COMMANDS) <= 36)

    class SendLog:
        def __init__(self):
            self.sent = []

        def send(self, address, value, now=None):
            self.sent.append((now, address, value))

    def decode(sent):
        """What CarController.CmdBit would run for these OSC sends (in order)."""
        mask = peak = state = hi = 0
        ran = []
        for _t, address, value in sent:
            bit = 1 << OSC_CMD_BITS.index(address)
            if value:
                mask |= bit
                peak |= bit
                continue
            mask &= 7 - bit
            if mask:
                continue
            sym, peak = peak, 0
            if sym == 7:
                state = 1
            elif state == 1:
                hi, state = sym, 2
            elif state == 2:
                state = 0
                ran.append((hi - 1) * 6 + sym)
        return ran

    log = SendLog()
    chan = CommandChannel(log)
    t = 0.0
    while t < 2.0:                              # bias + held 1.0 s, ABS tapped once at 1.2 s
        held = {"bias_up"} if t < 1.0 else ({"abs"} if 1.2 <= t < 1.25 else set())
        chan.step(held, t)
        t += 1.0 / 120
    ran = decode(log.sent)
    check("a held +/- button repeats, a tap sends once (%s)" % ran,
          ran[:3] == [20, 20, 20] and ran[-1] == 22 and ran.count(22) == 1 and not chan.busy())
    frames_ok = all(b[0] - a[0] >= CMD_FRAME_S - 1e-6 for a, b in zip(log.sent, log.sent[1:])
                    if a[0] != b[0])
    check("each frame is held at least %d ms" % (CMD_FRAME_S * 1000), frames_ok)
    check("saved command bindings are cleaned (bad ones dropped)",
          clean_commands({"abs": {"device": {"name": "W", "vid": 1, "pid": 2}, "button": 5},
                          "bias_up": {"button": 3}, "nonsense": {}}) ==
          {"abs": {"device": {"name": "W", "vid": 1, "pid": 2, "id": -1}, "button": 5}})

    print("SELFTEST FAILED: %d check(s)" % len(failed) if failed else "SELFTEST PASSED")
    return 1 if failed else 0


# ----------------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------------

def parse_args(argv=None):
    """Define and parse the command line."""
    parser = argparse.ArgumentParser(
        description="Drive a VRChat car with a Moza wheel and pedals by sending VRChat OSC input.",
        epilog="With no mode option the bridge runs (calibrating first if needed). Settings given "
               "here override %s for this run only." % CONFIG_NAME)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--calibrate", action="store_true",
                      help="redo the calibration wizard, then run")
    mode.add_argument("--list", action="store_true",
                      help="list detected game controllers and exit")
    mode.add_argument("--monitor", action="store_true",
                      help="show live raw axes/buttons of all controllers")
    mode.add_argument("--test", action="store_true",
                      help="send a synthetic steering sweep and pedal pulses (no hardware needed)")
    mode.add_argument("--selftest", action="store_true",
                      help="check the OSC encoding and maths, then exit")
    mode.add_argument("--probe-deadzone", action="store_true",
                      help="measure VRChat's steering deadzone with a slow steering staircase "
                           "(sit in a parked car, sim-wheel mode on)")
    mode.add_argument("--ffb-info", action="store_true",
                      help="show the force feedback device and its effects (plays nothing)")
    mode.add_argument("--ffb-test", action="store_true",
                      help="gentle force feedback check: asks you to hold the wheel first")
    for flag, key, kind, text in CLI_SETTINGS:
        parser.add_argument(flag, dest=key, type=kind, default=None, metavar=kind.__name__.upper(),
                            help=text)
    for key in INVERT_SETTINGS:
        parser.add_argument("--" + key.replace("_", "-"), dest=key, default=None,
                            action=argparse.BooleanOptionalAction,
                            help="flip the %s direction" % key.split("_")[1])
    for key, flag, text in SWITCH_SETTINGS:
        parser.add_argument(flag, dest=key, default=None, action=argparse.BooleanOptionalAction,
                            help=text)
    parser.add_argument("--config", metavar="PATH", help="use a different config file")
    parser.add_argument("--duration", type=float, default=0.0, metavar="SECONDS",
                        help="stop by itself after this long (for testing; default: until Ctrl+C)")
    return parser.parse_args(argv)


def main(argv=None):
    """Entry point: run the mode chosen on the command line and return the exit code."""
    raw = sys.argv[1:] if argv is None else list(argv)
    if "--ffb-window-process" in raw:          # internal: the FFB settings window's own process
        i = raw.index("--ffb-window-process")
        cfg = raw[raw.index("--config") + 1] if "--config" in raw else None
        return run_ffb_window_process(raw[i + 1], cfg)
    args = parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    path = Path(args.config) if args.config else Path(__file__).resolve().parent / CONFIG_NAME
    try:
        if args.selftest:
            return run_selftest()
        if args.list:
            return run_list()
        if args.monitor:
            return run_monitor(args.duration)
        if args.test or args.probe_deadzone or args.ffb_info or args.ffb_test:
            try:
                settings = load_config(path)
            except (FileNotFoundError, ConfigError):
                settings = DEFAULT_SETTINGS
            settings = finalise_settings(settings, args)
            if args.ffb_info:
                return run_ffb_info(settings, path)
            if args.ffb_test:
                return run_ffb_test(settings, path)
            if args.probe_deadzone:
                link = make_link(settings)
                link.poll(time.perf_counter())
                print("Probe -> %s:%d; VRChat log: %s" % (
                    settings["host"], settings["port"],
                    link.file_name() or "not found in %s" % (settings["vrchat_log_dir"]
                                                             or default_log_dir())))
                saved_path = path if path.exists() else None
                return run_with_sender(settings, lambda sender: run_probe(
                    settings, sender, link, saved_path))
            print("Test pattern -> %s:%d (steering sweep, throttle and brake pulses). "
                  "Ctrl+C to stop." % (settings["host"], settings["port"]))
            return run_with_sender(
                settings, lambda sender: run_test(settings, sender, args.duration))
        config = obtain_config(path, args.calibrate)
        if config is None:
            return 1
        config = finalise_settings(config, args)
        print("\nMoza -> VRChat OSC bridge: sending to %s:%d, polling at %d Hz." % (
            config["host"], config["port"], config["rate_hz"]))
        for control, title, _instruction in WIZARD_STEPS:
            print("  %-17s %s" % (title, describe_binding(control, config["bindings"][control])))
        extras = make_extras(config, path)
        if extras.ffb is not None and config.get("ffb_window", True):
            extras.ffb_window = FfbWindowLink(config, extras.ffb, path, extras)
            print(extras.ffb_window.start())
        print("Deadzone compensation: %.3f%s (auto-measure %s)." % (
            config["osc_deadzone_compensation"],
            " on the steering+drive length" if config["osc_deadzone_radial"] else "",
            "on" if config["auto_deadzone"] else "off"))
        return run_with_sender(
            config, lambda sender: run_bridge(config, sender, args.duration, extras),
            closers=[extras.close])
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
