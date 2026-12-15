"""LegendaryCard - Bridge - the whole bridge in ONE window (no console, no second window).

Tabs:
  Drive           live steering / throttle / brake / shifts, OSC, controllers, VRChat log, force feedback
  Controls        set (calibrate) each control by moving it - replaces the console wizard
  Steering        steering range / curve / deadzones / inverts + VRChat deadzone compensation
  Force feedback  the FFB sliders (applied live), test, device
  Wheel buttons   put car functions (button box, TC, ARB, brake bias, ABS) on wheel buttons
  Log             everything the bridge reports

The driving loop (moza_osc_bridge: OSC, force feedback, VRChat log reading) runs in a worker thread;
the window only shows its state and queues commands for it. Closing the window stops the loop, which
always sends "everything released" and takes the force off the wheel.
Start it with "LegendaryCard Bridge.pyw" (double-click) or:  python moza_bridge_app.py
"""

import ctypes
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

import bridge_live
import bridge_update
import moza_osc_bridge as mb

APP_TITLE = "LegendaryCard - Bridge"
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / mb.CONFIG_NAME
SMOKE_S = float(os.environ.get("MOZA_BRIDGE_SMOKE", "0") or 0)   # test mode: dead OSC port, no saving, auto-close
WINDOW_TITLE = APP_TITLE + (" (test)" if SMOKE_S > 0 else "")   # a test run and the real app never see each other


# ----------------------------------------------------------------------------- only one copy

class OnlyCopy:
    """Two open copies would both send to VRChat and overwrite each other's settings, so only one may run.

    The first copy owns a named Windows mutex until it ends. start() of another one shows the open window and
    returns False. A copy that is closing has no window with the normal title any more: then start() waits for it
    (the Restart button starts the new version while the old one is still ending).
    """

    WAIT_S = 15.0            # a copy without a window for this long is stuck: start anyway

    def __init__(self, title):
        self.title = title
        self.user = ctypes.WinDLL("user32")
        self.user.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        self.user.FindWindowW.restype = ctypes.c_void_p
        for name in ("IsIconic", "SetForegroundWindow"):
            getattr(self.user, name).argtypes = [ctypes.c_void_p]
        self.user.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.kernel = ctypes.WinDLL("kernel32")
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        self.kernel.CreateMutexW.restype = ctypes.c_void_p
        self.kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        self.mutex = self.kernel.CreateMutexW(None, 0, "Local\\" + title)

    def show_open_window(self):
        """Bring the window of the open copy (also of versions without this check) to the front; False if none."""
        window = self.user.FindWindowW("TkTopLevel", self.title)
        if not window:
            return False
        if self.user.IsIconic(window):
            self.user.ShowWindow(window, 9)            # SW_RESTORE
        self.user.SetForegroundWindow(window)
        return True

    def start(self):
        """True: this is the only copy now. Call it on the main thread, which then owns the mutex until the end."""
        until = time.monotonic() + self.WAIT_S
        while not self.show_open_window():
            if not self.mutex or self.kernel.WaitForSingleObject(self.mutex, 200) in (0, 0x80):   # free / owner ended
                return True
            if time.monotonic() > until:
                return True
        return False


# ----------------------------------------------------------------------------- output capture

class LogQueue:
    """sys.stdout / sys.stderr replacement: every printed line goes to the window's Log tab."""

    def __init__(self):
        self.q = queue.Queue()
        self.buf = ""

    def write(self, text):
        self.buf += str(text)
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self.q.put(time.strftime("%H:%M:%S  ") + line.rstrip())
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False

    def lines(self):
        out = []
        while True:
            try:
                out.append(self.q.get_nowait())
            except queue.Empty:
                return out


# ----------------------------------------------------------------------------- config

def load_or_default(path):
    """The saved config (bindings may be empty), or defaults; never raises."""
    try:
        return mb.load_config(path)
    except FileNotFoundError:
        pass
    except mb.ConfigError as exc:
        print("Config %s: %s - starting from what can be read." % (path.name, exc))
    config = dict(mb.DEFAULT_SETTINGS)
    config["bindings"] = dict.fromkeys(mb.CONTROLS)
    data = mb._read_json(path) or {}
    for key, default in mb.DEFAULT_SETTINGS.items():
        value = data.get(key)
        if value is not None and type(value) is type(default):
            config[key] = value
    for control in mb.CONTROLS:
        b = (data.get("bindings") or {}).get(control)
        if b:
            try:
                config["bindings"][control] = mb.check_binding(control, b)
            except (AttributeError, KeyError, TypeError, ValueError):
                pass
    config["commands"] = mb.clean_commands(data.get("commands"))
    return config


def clamp_settings(config):
    for key, (low, high) in mb.SETTING_LIMITS.items():
        config[key] = mb.clamp(config[key], low, high)
    return config


# ----------------------------------------------------------------------------- engine (worker thread)

class Engine:
    """Runs the OSC / force-feedback / log loop in a thread. The window talks to it through
    commands (functions run inside the loop) and reads `snap` for display."""

    def __init__(self, config, path):
        self.config, self.path = config, path
        self.cmds = queue.Queue()
        self.stop_evt = threading.Event()
        self.paused = False          # calibration running: send nothing
        self.rebind = False          # bindings changed: re-resolve devices
        self.snap = {"phase": "starting", "controls": (0.0, 0.0, 0.0, False, False), "sent": 0.0,
                     "rate": 0.0, "listening": None, "up": 0, "down": 0, "ffb_level": 0.0,
                     "ffb_state": "", "ffb_device": "", "extras": "", "missing": [], "dz": 0.0,
                     "dz_auto": True, "cmds": 0, "held": ()}
        self.extras = None
        self.watch = bridge_live.ButtonWatch()      # for the live view on the Wheel buttons tab
        self.thread = threading.Thread(target=self._run, name="bridge", daemon=True)

    def start(self):
        self.thread.start()

    def command(self, fn):
        self.cmds.put(fn)

    def stop(self, timeout=3.0):
        self.stop_evt.set()
        self.thread.join(timeout)

    # -- loop
    def _run(self):
        sender = None
        output = None
        try:
            cfg = self.config
            sender = mb.OscSender(cfg["host"], cfg["port"], cfg["keepalive_s"])
            sender.zero_all()
            print("Sending VRChat OSC to %s:%d at %d Hz." % (cfg["host"], cfg["port"], cfg["rate_hz"]))
            self.extras = mb.make_extras(cfg, self.path)
            output = mb.CarOutput(sender, cfg["shift_min_pulse_ms"] / 1000.0)
            while not self.stop_evt.is_set():
                self._run_commands()
                if self.paused:
                    self._idle(output, "paused (setting a control)")
                    continue
                if not any(cfg["bindings"].values()):
                    self._idle(output, "no controls set - open the Controls tab")
                    continue
                devices = mb.enumerate_devices(rescan=True)
                ids, missing = mb.resolve_bindings(cfg["bindings"], devices)
                if missing:
                    self.snap["missing"] = missing
                    self._idle(output, "waiting for " + " and ".join(missing), seconds=mb.RETRY_S)
                    continue
                self.snap["missing"] = []
                if self.extras.ffb is not None:
                    news = self.extras.ffb.retry(time.perf_counter())
                    if news:
                        print(news)
                print("Controllers connected - driving.")
                self.rebind = False
                lost = self._drive(ids, output)
                output.zero()
                if lost:
                    print("A controller stopped responding - outputs zeroed, waiting for it to come back.")
        except Exception:
            print("Bridge error:\n" + traceback.format_exc())
            self.snap["phase"] = "error - see the Log tab"
        finally:
            try:
                if output is not None:
                    output.zero()
                if self.extras is not None:
                    self.extras.stop_outputs()
                    self.extras.close()
            except Exception as exc:
                print("Clean-up problem: %s" % exc)
            if sender is not None:
                sender.close()
            print("Stopped - outputs zeroed and force feedback off.")

    def _run_commands(self):
        while True:
            try:
                fn = self.cmds.get_nowait()
            except queue.Empty:
                return
            try:
                fn(self)
            except Exception as exc:
                print("Command failed: %s" % exc)

    def _idle(self, output, phase, seconds=0.25):
        """Not driving: outputs released, force fading out, log still followed."""
        self.snap["phase"] = phase
        output.zero()
        self.snap["controls"] = (0.0, 0.0, 0.0, False, False)
        end = time.perf_counter() + seconds
        while time.perf_counter() < end and not self.stop_evt.is_set():
            now = time.perf_counter()
            if self.extras is not None:
                self.extras.tick(0.0, 0.0, now)
                self._publish(output, now)
            self._run_commands()
            if self.paused:
                self.watch.clear()         # the Set button is reading the controllers itself
            else:
                self.watch.feed({}, now)
            time.sleep(0.008 if self.watch.on else 0.02)

    def _drive(self, ids, output):
        cfg = self.config
        ticker = mb.Ticker(cfg["rate_hz"])
        cmd_ids = mb.command_ids(cfg)
        wanted = sorted(set(ids.values()) | set(cmd_ids.values()))
        sent = 0.0
        failures = 0
        self.snap["phase"] = "driving"
        try:
            while not self.stop_evt.is_set() and not self.paused and not self.rebind:
                states = {d: mb.read_joystick(d) for d in wanted}
                now = time.perf_counter()
                if None in states.values():
                    failures += 1
                    if failures >= mb.MAX_READ_FAILURES:
                        return True
                    self.extras.tick(sent, 0.0, now)
                else:
                    failures = 0
                    controls = mb.read_controls(cfg, ids, states)
                    held = mb.read_commands(cfg, cmd_ids, states)
                    if mb.clutch_pressed(cfg, ids, states):
                        held.add("clutch")
                    self.extras.note_rim(cfg, ids, states, now)
                    sent = mb.send_controls(controls, output, self.extras, now, held)
                    self.snap["controls"], self.snap["sent"], self.snap["held"] = controls, sent, tuple(held)
                self.watch.feed(states, now)
                self._run_commands()
                self._publish(output, now)
                ticker.wait(self.extras.feel_step(cfg, ids))
            return False
        finally:
            self.extras.stop_outputs()

    def _publish(self, output, now):
        s, x = self.snap, self.extras
        news = output.sender.listener_news(now)
        if news:
            print(news)
        for m in x.take_messages():
            print(m)
        s["rate"] = output.sender.packets_per_second(now)
        s["listening"] = output.sender.listening
        s["up"], s["down"] = output.up.count, output.down.count
        s["cmds"] = output.cmd.count
        f = x.ffb
        if f is not None:
            s["ffb_level"] = f.level if f.device is not None else 0.0
            s["ffb_state"] = f.state
            s["ffb_device"] = getattr(f.device, "name", "") if f.device is not None else (f.why or "none")
        s["extras"] = x.status(now)
        s["dz"], s["dz_auto"] = x.dz.value, x.dz.auto


# ----------------------------------------------------------------------------- calibration (capture)

def capture_axis(stop, kind, taken, progress, timeout=40.0):
    """GUI version of the wizard step: watch every axis, return the AxisTrack that did the movement."""
    devices = mb.enumerate_devices(rescan=True)
    if not devices:
        return None, "No game controller found - is the wheelbase on and plugged in?"
    tracks, settled_at, best = {}, None, None
    end = time.perf_counter() + timeout
    while not stop.is_set() and time.perf_counter() < end:
        for device in devices:
            state = mb.read_joystick(device.id)
            if state is None:
                continue
            for axis, value in enumerate(state.axes):
                key = (device.id, axis)
                if key in taken:
                    continue
                if key in tracks:
                    tracks[key].update(value)
                else:
                    tracks[key] = mb.AxisTrack(device, axis, value)
        now = time.perf_counter()
        best = max(tracks.values(), key=lambda t: t.travel, default=None)
        if best is not None and best.travel >= 0.05:
            progress("%s, axis %s: min %d  max %d  now %d" % (
                best.device.name, mb.AXIS_NAMES[best.axis], best.lo, best.hi, best.last))
            if not best.finished(kind):
                settled_at = None
            elif settled_at is None:
                settled_at = now
            elif now - settled_at >= 0.7:
                return best, None
        else:
            best = None
            progress("waiting for movement...")
        time.sleep(mb.WIZARD_POLL_S)
    if stop.is_set():
        return (best if best is not None and best.travel >= 0.05 else None), "stopped"
    return None, "Timed out - nothing finished moving."


def capture_button(stop, taken, timeout=30.0):
    devices = mb.enumerate_devices(rescan=True)
    if not devices:
        return None
    held = {}
    end = time.perf_counter() + timeout
    while not stop.is_set() and time.perf_counter() < end:
        for device in devices:
            state = mb.read_joystick(device.id)
            if state is None:
                continue
            fresh = state.buttons & ~held.get(device.id, state.buttons)
            held[device.id] = state.buttons
            for bit in range(mb.MAX_BUTTONS):
                if fresh >> bit & 1 and (device.id, bit + 1) not in taken:
                    return device, bit + 1
        time.sleep(mb.WIZARD_POLL_S)
    return None


def capture_binding(control, bindings, stop, progress):
    """(binding, problem) for one control, like mb.calibrate_step but without the console."""
    others = {n: b for n, b in bindings.items() if b and n != control}
    if control in mb.PADDLES:
        taken = {(b["device"]["id"], b["button"]) for n, b in others.items() if n in mb.PADDLES}
        progress("pull the paddle now...")
        found = capture_button(stop, taken)
        if found is None:
            return None, "No new button press seen."
        return {"device": mb.device_ref(found[0]), "button": found[1]}, None
    blockers = mb.PEDALS if control == "steering" else ("steering",)
    taken = {(b["device"]["id"], mb.AXIS_NAMES.index(b["axis"])) for n, b in others.items() if n in blockers}
    kind = "steering" if control == "steering" else "pedal"
    track, problem = capture_axis(stop, kind, taken, progress)
    if track is None:
        return None, problem
    if kind == "steering":
        return mb.steering_binding(track)
    binding, problem = mb.pedal_binding(track)
    if binding and any(mb.same_pedal(binding, others.get(p)) for p in mb.PEDALS):
        return None, "That is the same pedal as the other one."
    return binding, problem


# ----------------------------------------------------------------------------- window

def run_app():
    only = OnlyCopy(WINDOW_TITLE)
    if not only.start():
        return 0

    import tkinter as tk

    import bridge_theme as ui

    log = LogQueue()
    sys.stdout = sys.stderr = log
    config = clamp_settings(load_or_default(CONFIG_PATH))
    if SMOKE_S > 0:
        config["port"] = 39999
        config["ffb_enabled"] = False     # never grab the wheel's force feedback from a test run
        mb.save_config = lambda path, cfg: None
        mb.save_settings_to_file = lambda path, updates: True
        print("SMOKE TEST MODE: OSC to port 39999, nothing is saved, closing after %g s." % SMOKE_S)
    engine = Engine(config, CONFIG_PATH)

    root = tk.Tk()
    root.title(WINDOW_TITLE)
    win = ui.Window(root, APP_TITLE, mb.APP_VERSION)
    footer = win.footer
    updater = bridge_update.Updater(mb.APP_VERSION, sys.executable if getattr(sys, "frozen", False) else None)
    restart_after = []

    def save_all(note=True):
        if engine.extras is not None:     # keep the deadzone value the loop is using
            config["osc_deadzone_compensation"] = round(engine.extras.dz.value, 4)
            config["osc_deadzone_radial"] = engine.extras.dz.radial
            config["auto_deadzone"] = engine.extras.dz.auto
        try:
            mb.save_config(CONFIG_PATH, config)
            if note:
                footer.set("Saved %s." % CONFIG_PATH.name)
            return True
        except OSError as exc:
            footer.set("Could not save: %s" % exc)
            return False

    def help_slab(parent, text, px, y, h):
        slab = ui.box(parent, ui.STRIP, left=ui.GOLD_EDGE, x=18, y=y, relwidth=1, width=-36, height=h)
        lab = ui.label(slab, text, ui.font("text", px), anchor="w", justify="left")
        lab.place(x=17, y=0, relwidth=1, width=-30, relheight=1)
        lab.bind("<Configure>", lambda e: lab.configure(wraplength=e.width))
        return slab

    # ---------------- Drive tab: the card with the live inputs, and the state of the connections next to it
    drive = win.add("Drive", 112)
    card = ui.box(drive, ui.STRIP, x=18, y=14, relwidth=1, width=-434, relheight=1, height=-28)

    def card_head(y, text):
        head = ui.box(card, ui.DEEP, x=4, y=y, relwidth=1, width=-8, height=26)
        ui.box(head, "#4f3a16", x=0, y=25, relwidth=1, height=1)
        ui.caps(head, text, ui.GOLD_TEXT, spacing=1.4).place(x=18, y=3)
        ui.picture(head, "diamond", relx=1, x=-26, y=9, width=8, height=8)
        return head

    card_head(4, "Status")
    phase = ui.FitLabel(card, [ui.font("ui", 28), ui.font("ui", 20), ui.font("ui", 15)], ui.WHITE)
    phase.place(x=42, y=34, relwidth=1, width=-64, height=60)
    pillar = ui.box(card, ui.GOLD, x=22, y=46, width=6, height=36)
    foil = ui.box(card, "#381f06", x=4, y=98, relwidth=1, width=-8, height=8)
    ui.picture(foil, "foil", relx=.5, y=0, anchor="n", width=540, height=8)
    card_head(106, "Live inputs")
    ui.box(card, ui.SCREEN, x=4, y=132, relwidth=1, width=-8, height=268)
    stats = {}
    for i, (key, name, num_colour, bar_colour, centred) in enumerate((
            ("steer", "Steering", ui.GOLD_TEXT, ui.GOLD, True), ("throttle", "Throttle", ui.OK_TEXT, "#4cd985", False),
            ("brake", "Brake", ui.ERR_TEXT, "#db171c", False), ("ffb", "Force feedback", "#85c7f2", "#4da6e8", True))):
        stats[key] = ui.StatRow(card, name, num_colour, bar_colour, centred)
        stats[key].place(x=4, y=136 + 66 * i, relwidth=1, width=-8, height=62)
    ui.box(card_head(400, "Counters"), "#4f3a16", x=0, y=0, relwidth=1, height=1)
    counters = ui.Counters(card, ("Upshifts", "Downshifts", "Button commands"))
    counters.place(x=4, y=426, relwidth=1, width=-8, height=132)
    ui.foil_edges(card, ui.CARD_FOIL, 4)
    ui.foil_corners(card, "card_", 14)

    side = ui.box(drive, ui.SCREEN, relx=1, x=-400, y=14, width=382, relheight=1, height=-28)
    strip = tk.Frame(side, bg=ui.STRIP, height=28)
    strip.pack(fill="x")
    ui.title_strip(strip, "Bridge status", x=0, y=0, relwidth=1)
    info, info_labels = {k: tk.StringVar(value="-") for k in ("osc", "devices", "seat", "log", "ffb", "dz")}, {}
    for label, key in (("VRChat OSC", "osc"), ("Controllers", "devices"), ("In the car", "seat"), ("VRChat log", "log"),
                       ("Force feedback", "ffb"), ("Steering deadzone", "dz")):
        row = ui.box(side, ui.ROW)
        row.pack(fill="x", pady=(2, 0))
        tk.Frame(row, bg=ui.ROW, width=0, height=50).pack(side="left")        # at least 50 high, more for long texts
        ui.label(row, label, ui.font("ui", 13), ui.MUTED, anchor="w").place(x=12, rely=.5, anchor="w")
        info_labels[key] = ui.label(row, info[key], ui.font("mono", 13), ui.WHITE, justify="left", anchor="w",
                                    wraplength=236)
        info_labels[key].pack(side="left", padx=(138, 0), pady=2)
    seat_on = tk.BooleanVar(value=bool(config.get("seat_gate", True)))

    def seat_toggle():
        config["seat_gate"] = bool(seat_on.get())
        engine.command(lambda e, v=config["seat_gate"]: e.extras and setattr(e.extras, "seat_gate", v))
        save_all()

    seat_slab = ui.box(side, ui.STRIP, left=ui.GOLD_EDGE)
    seat_slab.pack(fill="x", pady=(14, 0))
    ui.CheckBox(seat_slab, "Only send wheel inputs while I sit in a car (so the wheel can't move my avatar)", seat_on,
                seat_toggle, wraplength=324).pack(anchor="w", padx=(17, 0), pady=(13, 0))
    ui.label(seat_slab, "Enable OSC in VRChat (Action menu > Options > OSC > Enabled), sit in the car and turn on "
                        "sim-wheel mode for force feedback.", ui.font("text", 12), ui.MUTED, justify="left",
             wraplength=324).pack(anchor="w", padx=(45, 0), pady=(8, 13))

    upd_on = tk.BooleanVar(value=bool(config.get("auto_update", True)))

    def upd_toggle():
        config["auto_update"] = bool(upd_on.get())
        save_all()

    upd_slab = ui.box(side, ui.STRIP, left=ui.GOLD_EDGE)
    upd_slab.pack(fill="x", pady=(10, 0))
    ui.CheckBox(upd_slab, "Keep the app up to date from GitHub", upd_on, upd_toggle, wraplength=324).pack(
        anchor="w", padx=(17, 0), pady=(11, 11))

    def draw():
        s = engine.snap
        steer, thr, brk, up, down = s["controls"]
        stats["steer"].set(mb.clamp(steer, -1, 1), "%+.3f" % steer, "(sent %+.3f)" % s["sent"])
        stats["throttle"].set(thr, "%.0f %%" % (thr * 100))
        stats["brake"].set(brk, "%.0f %%" % (brk * 100))
        stats["ffb"].set(mb.clamp(s["ffb_level"], -1, 1), "%+.0f %%" % (s["ffb_level"] * 100), s["ffb_state"])
        held = ["UP"] * bool(up) + ["DOWN"] * bool(down)
        held += sorted(mb.COMMAND_BY_KEY.get(k, (k, "CLUTCH IN"))[1] for k in s["held"])
        counters.set((s["up"], s["down"], s["cmds"]), tuple(held))

    # ---------------- Controls tab
    ctl = win.add("Controls", 132)
    help_slab(ctl, "Click Set, then move that control. Steering: centre the wheel first, then turn fully LEFT, fully "
                   "RIGHT and back to centre. Pedals: press fully and release. Paddles: pull once. Nothing is sent to "
                   "VRChat while a control is being set.", 13, 14, 52)
    desc = {}
    capture = {"stop": None, "control": None}
    set_buttons = {}
    ctl_rows = {}

    def style_control(control):
        """The row of the control that is being set is gold; 'not set' is grey."""
        row, name, value = ctl_rows[control]
        active = capture["control"] == control
        bg = "#362d1d" if active else ui.ROW
        edge = "#c4902e" if active else ui.ROW
        row.configure(bg=bg, highlightbackground=edge, highlightcolor=edge)
        row.strip.configure(bg=ui.GOLD_LIGHT if active else ui.ROW)
        name.configure(bg=bg, fg=ui.GOLD_LIGHT if active else ui.WHITE)
        value.configure(bg=bg, fg=ui.WHITE if active else ui.LABEL if config["bindings"][control] else ui.MUTED)

    def refresh_bindings():
        for control in mb.CONTROLS:
            desc[control].set(mb.describe_binding(control, config["bindings"][control]))
            style_control(control)

    def style_bar(slab, message, button, active):
        """Message line at the bottom of a tab: gold while the app waits for a movement or a button."""
        bg = "#2c2519" if active else ui.STRIP
        edge = "#c4902e" if active else ui.STRIP
        slab.configure(bg=bg, highlightbackground=edge, highlightcolor=edge)
        slab.strip.configure(bg=ui.GOLD_LIGHT if active else ui.GREY_EDGE)
        message.configure(bg=bg)
        button.set_kind("gold" if active else "normal")
        button.state(["!disabled" if active else "disabled"])

    def finish_capture(control, binding, problem):
        capture["stop"], capture["control"] = None, None
        for b in set_buttons.values():
            b.state(["!disabled"])
        style_bar(ctl_bar, cap_msg, cancel_btn, False)
        if binding:
            config["bindings"][control] = mb.check_binding(control, binding)
            save_all(note=False)
            cap_msg.set("%s set: %s  (saved)" % (control.capitalize(), mb.describe_binding(control, binding)))
            print("Control %s set: %s" % (control, mb.describe_binding(control, binding)))
            engine.command(lambda e: setattr(e, "rebind", True))
        else:
            cap_msg.set("%s not changed: %s" % (control.capitalize(), problem or "cancelled"))
        refresh_bindings()
        engine.command(lambda e: setattr(e, "paused", False))

    def start_capture(control):
        if capture["stop"] is not None:
            return
        engine.command(lambda e: setattr(e, "paused", True))
        stop = threading.Event()
        capture["stop"], capture["control"] = stop, control
        for b in set_buttons.values():
            b.state(["disabled"])
        style_bar(ctl_bar, cap_msg, cancel_btn, True)
        style_control(control)
        title = dict((c, t) for c, t, _i in mb.WIZARD_STEPS)[control]
        instruction = dict((c, i) for c, _t, i in mb.WIZARD_STEPS)[control].replace("  (or press Enter to skip)", "")
        cap_msg.set("%s: %s" % (title, instruction))
        bindings = dict(config["bindings"])

        def work():
            time.sleep(0.3)              # let the loop pause first
            binding, problem = capture_binding(control, bindings, stop,
                                               lambda t: root.after(0, cap_msg.set, "%s: %s" % (title, t)))
            if stop.is_set() and problem == "stopped":
                binding, problem = None, "cancelled"
            root.after(0, finish_capture, control, binding, problem)

        threading.Thread(target=work, daemon=True).start()

    def clear(control):
        config["bindings"][control] = None
        refresh_bindings()
        save_all(note=False)
        engine.command(lambda e: setattr(e, "rebind", True))
        cap_msg.set("%s cleared (saved)." % control.capitalize())

    head = ui.box(ctl, ui.STRIP, left=ui.GOLD_EDGE, x=18, y=76, relwidth=1, width=-36, height=28)
    ui.caps(head, "Control", spacing=1.2).place(x=17, y=5)
    ui.caps(head, "Assigned input", ui.MUTED, spacing=1.2).place(x=227, y=5)
    ui.caps(head, "Actions", ui.MUTED, spacing=1.2).place(relx=1, x=-19, y=5, anchor="ne")
    for i, (control, title, _instr) in enumerate(mb.WIZARD_STEPS):
        row = ui.box(ctl, ui.ROW, left=ui.ROW, border=ui.ROW, x=18, y=106 + 46 * i, relwidth=1, width=-36, height=44)
        name = ui.label(row, title, ui.font("ui", 14), ui.WHITE, anchor="w")
        name.place(x=16, y=12, width=208, height=18)
        value = desc[control] = ui.FitLabel(row, [ui.font("mono", 13), ui.font("mono", 12)], ui.LABEL)
        value.place(x=226, y=4, relwidth=1, width=-420, height=34)
        ctl_rows[control] = (row, name, value)
        b = ui.Button(row, "Set", lambda c=control: start_capture(c))
        b.place(relx=1, x=-182, y=6, width=78, height=30)
        set_buttons[control] = b
        if control in mb.PADDLES or control in mb.CLUTCHES:
            ui.Button(row, "Clear", lambda c=control: clear(c)).place(relx=1, x=-96, y=6, width=78, height=30)
    ctl_bar = ui.box(ctl, ui.STRIP, left=ui.GREY_EDGE, left_w=4, border=ui.STRIP, x=18, y=438, relwidth=1, width=-36,
                     height=52)
    cancel_btn = ui.Button(ctl_bar, "Cancel", lambda: capture["stop"] and capture["stop"].set())
    cancel_btn.place(x=17, y=8, width=104, height=34)
    cap_msg = ui.FitLabel(ctl_bar, [ui.font("ui", 14), ui.font("ui", 12)], ui.GOLD_LIGHT)
    cap_msg.place(x=141, y=4, relwidth=1, width=-160, height=42)
    style_bar(ctl_bar, cap_msg, cancel_btn, False)
    help_slab(ctl, "Clutch paddles: pulled past halfway, the clutch opens - rev the engine, then let go for a faster "
                   "launch or a clutch kick. The gearbox stays semi-automatic.", 13, 502, 66).strip.configure(
        bg=ui.GREY_EDGE)
    refresh_bindings()

    # ---------------- shared slider helper
    def slider_rows(parent, specs, heads, y0, row_h, small, on_change):
        """specs: (setting, label, lo, hi, scale, fmt, tip), shown in two columns. Returns {setting: (var, show)}."""
        out = {}
        half = (len(specs) + 1) // 2
        head_h = 24 if small else 28
        px = 13 if small else 14
        for c, title in enumerate(heads):
            col = ui.box(parent, ui.SCREEN, relx=.5 * c, x=7 if c else 18, y=y0, relwidth=.5, width=-25,
                         height=head_h + (row_h + 2) * half)
            ui.title_strip(col, title, head_h, x=0, y=0, relwidth=1)
            for i, (key, label, lo, hi, scale, fmt, tip) in enumerate(specs[c * half:(c + 1) * half]):
                row = ui.box(col, ui.ROW, x=0, y=head_h + 2 + (row_h + 2) * i, relwidth=1, height=row_h)
                top = 7 if small else 10
                ui.label(row, label, ui.font("ui", px), ui.WHITE, anchor="w").place(x=14, y=top, height=18)
                val = ui.label(row, "", ui.font("mono", px, True), ui.GOLD_TEXT, anchor="e")
                val.place(relx=1, x=-14, y=top, height=18, anchor="ne")
                var = tk.DoubleVar(value=float(config[key]) * scale)

                def show(v=var, lab=val, f=fmt):
                    lab.configure(text=f % (v.get()))

                def changed(_value, k=key, v=var, sc=scale, f=show):
                    lo_, hi_ = mb.SETTING_LIMITS.get(k, (-1e9, 1e9))
                    config[k] = mb.clamp(round(v.get(), 3) / sc, lo_, hi_)
                    f()
                    on_change(k)

                ui.Slider(row, var, lo, hi, changed, small).place(
                    x=14 - ui.Slider.PAD, y=26 if small else 34, relwidth=1, width=2 * ui.Slider.PAD - 28,
                    height=16 if small else 18)
                tip_l = ui.label(row, tip, ui.font("text", 12), ui.MUTED, anchor="nw", justify="left")
                tip_l.place(x=14, y=42 if small else 57, relwidth=1, width=-28, height=row_h - (43 if small else 60))
                tip_l.bind("<Configure>", lambda e, w=tip_l: w.configure(wraplength=e.width))
                show()
                out[key] = (var, show)
        return out

    # ---------------- Steering tab
    st = win.add("Steering & pedals", 192)
    st_specs = (
        ("steering_range_fraction", "Wheel travel to full lock", 5, 100, 100.0, "%.0f %%",
         "Part of the wheel's rotation that gives full steering lock (50 % of 900 deg = 225 deg each way)."),
        ("steering_gamma", "Steering curve", 0.5, 3.0, 1.0, "%.2f", ">1 = gentler near the centre."),
        ("steering_deadzone", "Steering deadzone", 0, 20, 100.0, "%.0f %%", "Ignore this much around the centre."),
        ("throttle_deadzone", "Throttle deadzone", 0, 20, 100.0, "%.0f %%", "Ignore the first bit of pedal travel."),
        ("brake_deadzone", "Brake deadzone", 0, 20, 100.0, "%.0f %%", "Ignore the first bit of pedal travel."),
        ("brake_gamma", "Brake curve", 0.5, 3.0, 1.0, "%.2f", ">1 = softer initial bite, more range at the top."),
    )
    slider_rows(st, st_specs, ("Steering", "Pedals"), 14, 100, False, lambda k: None)   # read live by the loop
    inv = ui.box(st, ui.ROW, left=ui.GREY_EDGE, x=18, y=362, relwidth=1, width=-36, height=54)
    ui.caps(inv, "Invert axes", ui.MUTED, spacing=1.2).pack(side="left", padx=(19, 0))
    inv_vars = {}
    for key in mb.INVERT_SETTINGS:
        v = tk.BooleanVar(value=bool(config[key]))
        inv_vars[key] = v
        ui.CheckBox(inv, "Invert " + key.split("_")[1], v,
                    lambda k=key, vv=v: config.__setitem__(k, bool(vv.get()))).pack(side="left", padx=(36, 0))
    ui.title_strip(st, "VRChat steering deadzone compensation", x=18, y=428, relwidth=1, width=-36)
    dzf = ui.box(st, ui.ROW, x=18, y=458, relwidth=1, width=-36, height=58)
    dz_text = tk.StringVar(value="")
    readout = ui.box(dzf, ui.DEEP, border="#454652", x=16, y=12, width=236, height=34)
    ui.label(readout, dz_text, ui.font("mono", 14), ui.WHITE, anchor="w").place(x=14, rely=.5, anchor="w")
    for label, key, x, w in (("-", "[", -340, 44), ("+", "]", -288, 44), ("None", "0", -236, 88),
                             ("Auto on/off", "a", -140, 124)):
        ui.Button(dzf, label, lambda k=key: engine.command(
            lambda e, kk=k: e.extras and e.extras.key(kk, time.perf_counter())), "gold" if key == "a" else "normal",
                  f=ui.font("mono", 16, True) if w == 44 else None).place(relx=1, x=x, y=12, width=w, height=34)
    ui.Button(st, "Save", save_all, "primary").place(relx=1, x=-154, y=534, width=136, height=36)

    # ---------------- Force feedback tab
    ff = win.add("Force feedback", 168)
    ffb_on = tk.BooleanVar(value=bool(config["ffb_enabled"]))
    ffb_inv = tk.BooleanVar(value=bool(config["ffb_invert"]))

    def ffb_changed(_key=None):
        engine.command(lambda e: e.extras and e.extras.ffb and e.extras.ffb.settings_changed(time.perf_counter()))

    def toggles():
        config["ffb_enabled"], config["ffb_invert"] = bool(ffb_on.get()), bool(ffb_inv.get())
        ffb_changed()

    tg = ui.box(ff, ui.STRIP, left=ui.GOLD_EDGE, x=18, y=14, relwidth=1, width=-36, height=44)
    ui.CheckBox(tg, "Force feedback on", ffb_on, toggles).pack(side="left", padx=(19, 0))
    ui.CheckBox(tg, "Invert direction", ffb_inv, toggles).pack(side="left", padx=(36, 0))
    ff_specs = tuple((k, label, lo, hi, scale, "%.0f" + unit.replace("%", " %%"), tip)
                     for k, label, lo, hi, scale, unit, tip in mb.FFB_WINDOW_SLIDERS)
    ff_vars = slider_rows(ff, ff_specs, ("Forces & surface", "Effects & filtering"), 68, 62, True, ffb_changed)
    dev = ui.box(ff, ui.STRIP, left=ui.GOLD_EDGE, border="#363740", x=18, y=484, relwidth=1, width=-36, height=38)
    ffb_dev = ui.FitLabel(dev, [ui.font("mono", 13), ui.font("mono", 12)], ui.WHITE)
    ffb_dev.place(x=16, y=2, relwidth=1, width=-28, height=32)

    def ffb_test():
        def t(e):
            if e.extras and e.extras.ffb:
                print(e.extras.ffb.test_nudge(time.perf_counter()))
            else:
                print("Force feedback is not running.")
        engine.command(t)

    def ffb_defaults():
        for k in mb.FFB_WINDOW_KEYS:
            config[k] = mb.DEFAULT_SETTINGS[k]
        for k, (var, show) in ff_vars.items():
            var.set(config[k] * dict((s[0], s[4]) for s in ff_specs)[k])
            show()
        ffb_on.set(bool(config["ffb_enabled"]))
        ffb_inv.set(bool(config["ffb_invert"]))
        ffb_changed()
        footer.set("Force feedback defaults restored (not saved yet).")

    ui.Button(ff, "Test (hold the wheel)", ffb_test, "gold").place(x=18, y=538, width=186, height=34)
    ui.Button(ff, "Defaults", ffb_defaults).place(x=214, y=538, width=108, height=34)
    ui.Button(ff, "Save", save_all, "primary").place(relx=1, x=-154, y=537, width=136, height=36)

    # ---------------- Wheel buttons tab
    wbt = win.add("Wheel buttons", 164)
    help_slab(wbt, "Click Set, then press a button or turn a knob. They work while you sit in the car with sim-wheel mode "
                   "on; hold + or - to keep stepping.", 12, 10, 26)
    config.setdefault("commands", {})
    cmd_desc = {}
    cmd_set = {}
    cmd_rows = {}
    cmd_cap = {"stop": None, "key": None}
    per_col = (len(mb.COMMANDS) + 1) // 2
    pitch = 28                                  # 14 rows end above the live view
    pressed_rows = {}                           # key: (count, down) = pressed now, "before" = shortly before

    def short_button(binding):
        if not binding:
            return "-"
        return "%s  %s" % (mb.button_name(binding["button"]), binding["device"]["name"].split(" ")[0])

    def refresh_cmds():
        """Text and look of all rows: gold = has a button, brighter = waiting for its button now."""
        for key in mb.COMMAND_KEYS:
            bound = bool(config["commands"].get(key))
            active = cmd_cap["key"] == key
            cmd_desc[key].set("press a button..." if active else short_button(config["commands"].get(key)))
            row, name, value, buttons, arrow, badge = cmd_rows[key]
            gold = bound or active
            mark = None if active else pressed_rows.get(key)
            on = mark is not None and mark != "before"
            bg = "#4a3b1d" if active else "#1b2d24" if on else "#352e20" if bound else ui.STAT
            edge = "#3da86a" if on else ui.GOLD_EDGE if mark or active else bg
            row.configure(bg=bg, highlightbackground=edge, highlightcolor=edge)
            row.strip.configure(bg=ui.OK_TEXT if on else ui.GOLD_TEXT if gold else ui.STAT)
            name.configure(bg=bg, fg=ui.WHITE if gold else ui.LABEL, font=ui.font("text", 13, gold))
            value.configure(bg=bg, fg=ui.OK_TEXT if on else ui.GOLD_LIGHT if gold else ui.MUTED, font=ui.font("mono", 12, gold))
            if on:
                arrow.configure(bg=bg)
                arrow.place(x=8, y=5, width=10, height=16)
                badge.configure(text="ON" if mark[0] < 2 else "x%d" % min(mark[0], 99))
                badge.place(relx=1, x=-151, y=4, width=34, height=18)
            else:
                arrow.place_forget()
                badge.place_forget()
            for b in buttons:
                b.set_kind("small_gold" if gold else "small")

    def show_presses():
        """Once per tick while the tab is open: the live view, and the rows of the pressed buttons."""
        where = {}
        for key, binding in list(config["bindings"].items()) + list(config["commands"].items()):
            if binding and "button" in binding:
                device = mb.find_device(binding["device"], engine.watch.devices or ())
                if device is not None:
                    where.setdefault((device.id, binding["button"]), []).append(key)
        labels = {"upshift": "Upshift", "downshift": "Downshift"}
        dock.update_presses(engine.watch, {
            at: " / ".join(labels.get(k) or mb.COMMAND_BY_KEY[k][1] for k in keys if k in labels or k in mb.COMMAND_BY_KEY)
            for at, keys in where.items()})
        now_on, before = dock.presses.marks(time.perf_counter())
        rows = {}
        for at, keys in where.items():
            for key in keys:
                if at in now_on:
                    rows[key] = now_on[at]
                elif at in before:
                    rows[key] = "before"
        if rows != pressed_rows:
            pressed_rows.clear()
            pressed_rows.update(rows)
            refresh_cmds()

    def taken_buttons(skip):
        taken = {(b["device"]["id"], b["button"]) for n, b in config["bindings"].items() if b and n in mb.PADDLES}
        taken |= {(b["device"]["id"], b["button"]) for k, b in config["commands"].items() if b and k != skip}
        return taken

    def finish_cmd(key, found):
        cmd_cap["stop"] = cmd_cap["key"] = None
        for b in cmd_set.values():
            b.state(["!disabled"])
        label = mb.COMMAND_BY_KEY[key][1]
        if found:
            config["commands"][key] = mb.check_binding(key, {"device": mb.device_ref(found[0]), "button": found[1]})
            save_all(note=False)
            dock.result(True, "%s: %s saved" % (label, mb.button_name(found[1])), found[0].name)
            print("Wheel button for %s: %s, %s" % (label, found[0].name, mb.button_name(found[1])))
            engine.command(lambda e: setattr(e, "rebind", True))
        else:
            dock.result(False, "%s: not changed" % label, "No new button was pressed.")
        refresh_cmds()
        engine.command(lambda e: setattr(e, "paused", False))

    def start_cmd(key):
        if cmd_cap["stop"] is not None or capture["stop"] is not None:
            return
        engine.command(lambda e: setattr(e, "paused", True))
        stop = threading.Event()
        cmd_cap["stop"], cmd_cap["key"] = stop, key
        for b in cmd_set.values():
            b.state(["disabled"])
        refresh_cmds()
        dock.wait_for(mb.COMMAND_BY_KEY[key][1])
        taken = taken_buttons(key)

        def work():
            time.sleep(0.3)              # let the loop pause first
            found = capture_button(stop, taken)
            root.after(0, finish_cmd, key, found)

        threading.Thread(target=work, daemon=True).start()

    def clear_cmd(key):
        config["commands"].pop(key, None)
        refresh_cmds()
        save_all(note=False)
        engine.command(lambda e: setattr(e, "rebind", True))
        dock.result(True, "%s: button removed" % mb.COMMAND_BY_KEY[key][1])

    for c in range(2):
        col = ui.box(wbt, ui.SCREEN, relx=.5 * c, x=7 if c else 18, y=44, relwidth=.5, width=-25, height=26 + pitch * per_col)
        head = ui.box(col, ui.STRIP, left=ui.GOLD_EDGE, x=0, y=0, relwidth=1, height=24)
        ui.caps(head, "Function", spacing=1).place(x=13, y=3)
        ui.caps(head, "Bound button", ui.MUTED, spacing=1).place(relx=.36, y=3)
        ui.caps(head, "Actions", ui.MUTED, spacing=1).place(relx=1, x=-5, y=3, anchor="ne")
        for i, (key, label, _number, _repeat) in enumerate(mb.COMMANDS[c * per_col:(c + 1) * per_col]):
            row = ui.box(col, ui.STAT, left=ui.STAT, border=ui.STAT, x=0, y=26 + pitch * i, relwidth=1, height=pitch - 2)
            name = ui.label(row, label, anchor="w")
            name.place(x=20, y=4, relwidth=.36, width=-22, height=18)
            cmd_desc[key] = tk.StringVar()
            value = ui.label(row, cmd_desc[key], ui.font("mono", 12), ui.MUTED, anchor="w")
            value.place(relx=.36, y=4, relwidth=.64, width=-152, height=18)
            b = ui.Button(row, "Set", lambda k=key: start_cmd(k), "small")
            b.place(relx=1, x=-113, y=2, width=48, height=22)
            cmd_set[key] = b
            b2 = ui.Button(row, "Clear", lambda k=key: clear_cmd(k), "small")
            b2.place(relx=1, x=-59, y=2, width=54, height=22)
            arrow = tk.Canvas(row, bd=0, highlightthickness=0)
            arrow.create_polygon(1, 3, 8, 8, 1, 13, fill=ui.OK_TEXT)
            badge = ui.label(row, "", ui.font("ui", 12), ui.OK_TEXT, bg=ui.DEEP)
            cmd_rows[key] = (row, name, value, (b, b2), arrow, badge)

    def cancel_cmd(_event=None):
        if cmd_cap["stop"] is not None:
            cmd_cap["stop"].set()

    dock = bridge_live.LiveDock(wbt, cancel_cmd)
    dock.place(x=18, y=466, relwidth=1, width=-36, height=dock.HEIGHT)
    root.bind("<Escape>", cancel_cmd, add="+")
    refresh_cmds()

    # ---------------- Log tab
    lg = win.add("Log", 96)
    ui.title_strip(lg, "Bridge log", x=18, y=14, relwidth=1, width=-36)
    frame = ui.box(lg, ui.LOG_BG, border="#363740", x=18, y=44, relwidth=1, width=-36, relheight=1, height=-58)
    text = tk.Text(frame, wrap="word", font=ui.font("mono", 13), state="disabled", bg=ui.LOG_BG, fg=ui.LABEL, bd=0,
                   highlightthickness=0, padx=16, pady=12, spacing1=3, spacing3=4, selectbackground=ui.GOLD_DARK,
                   selectforeground=ui.WHITE, inactiveselectbackground=ui.CARD)
    text.tag_configure("time", foreground=ui.MUTED)
    text.tag_configure("set", foreground=ui.GOLD_TEXT)
    text.tag_configure("warn", foreground=ui.WARN_TEXT)
    sb = ui.Scrollbar(frame, text.yview)
    text.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)

    def add_log(line):
        low = line.lower()
        tag = "set" if line[10:].startswith(("Control ", "Wheel button for ")) else \
            "warn" if any(w in low for w in ("error", "could not", "failed", "not listening", "traceback")) else ""
        text.insert("end", line[:10], "time", line[10:] + "\n", tag)

    # ---------------- refresh
    shown = {}

    def put(key, value, colour=ui.WHITE):
        """Only touch the window when a text or its colour changed."""
        if shown.get(key) != (value, colour):
            shown[key] = (value, colour)
            info[key].set(value)
            info_labels[key].configure(fg=colour)

    def tick():
        lines = log.lines()
        if lines:
            text.configure(state="normal")
            for line in lines:
                add_log(line)
            text.see("end")
            text.configure(state="disabled")
            footer.set(lines[-1][10:][:150])
        s = engine.snap
        ph = s["phase"]
        if ph == "driving" and "seat: not in a car" in s["extras"]:
            ph = "ready - sit in a car to drive"
        kind = "ok" if ph == "driving" else "error" if ph.startswith("error") else "waiting"
        ph = {"driving": "Driving"}.get(ph, ph[:1].upper() + ph[1:])
        phase.set(ph)
        win.badge.set(kind, ph)
        if shown.get("kind") != kind:
            shown["kind"] = kind
            pillar.configure(bg=ui.BADGES[kind][2])
        listen = {None: "no reply yet", False: "NOT LISTENING (is VRChat running with OSC on?)", True: "VRChat is listening"}
        put("osc", "%s:%d  %3.0f packets/s  -  %s" % (config["host"], config["port"], s["rate"],
                                                     listen.get(s["listening"], "?")),
            ui.WARN_TEXT if s["listening"] is False else ui.WHITE)
        put("devices", "waiting for " + " and ".join(s["missing"]) if s["missing"] else
            ("connected" if s["phase"] == "driving" else "-"),
            ui.WAIT_TEXT if s["missing"] else ui.OK_TEXT if s["phase"] == "driving" else ui.WHITE)
        parts = s["extras"].split(" | ") if s["extras"] else []
        put("dz", parts[0] if parts else "-")
        put("log", next((p for p in parts if p.startswith("log")), "-"))
        seat = next((p for p in parts if p.startswith("seat: ")), "")
        put("seat", {"seat: in car, inputs on": "Yes - wheel inputs on",
                     "seat: not in a car, inputs off": "No - wheel inputs off (sit in a car to drive)",
                     "seat: inputs always on": "Not checked - wheel inputs always on"}.get(seat, "-"),
            ui.OK_TEXT if seat == "seat: in car, inputs on" else ui.WHITE)
        put("ffb", "%s  -  device: %s" % (s["ffb_state"] or "-", s["ffb_device"] or "-"))
        ffb_dev.set("Version %s    Device: %s    State: %s    Force now: %+.0f %%" % (
            mb.APP_VERSION, s["ffb_device"] or "-", s["ffb_state"] or "-", s["ffb_level"] * 100))
        dz_text.set("Compensation %.3f  (%s)" % (s["dz"], "auto" if s["dz_auto"] else "manual"))
        watching = win.current is wbt and root.state() != "iconic"
        if watching != engine.watch.on:
            engine.watch.on = watching
            dock.presses.reset()
            engine.watch.events.clear()
        if watching:
            show_presses()
        if updater.ready and not shown.get("update"):
            shown["update"] = True
            win.notice("Restart to get %s" % updater.ready, update_now)
        draw()
        root.after(50, tick)

    def update_now():
        restart_after.append(True)
        on_close()

    def on_close():
        if capture["stop"] is not None:
            capture["stop"].set()
        if cmd_cap["stop"] is not None:
            cmd_cap["stop"].set()
        footer.set("Stopping...")
        root.title(APP_TITLE + " - closing")           # a copy opened now waits for this one instead of showing it
        root.update_idletasks()
        engine.stop()
        save_all(note=False)
        updater.stop()
        installed = bool(restart_after or config["auto_update"]) and updater.install()
        root.destroy()
        if installed and restart_after:
            updater.restart()

    root.protocol("WM_DELETE_WINDOW", on_close)
    print("%s - config %s" % (APP_TITLE, CONFIG_PATH))
    if not any(config["bindings"].values()):
        win.select(ctl)
        cap_msg.set("No controls set yet: click Set next to each control.")
    engine.start()
    if SMOKE_S <= 0:
        updater.start(config["auto_update"])
    root.after(50, tick)
    if SMOKE_S > 0:
        def smoke_end():
            shown_log = text.get("1.0", "end")
            on_close()
            try:
                (APP_DIR / "moza_smoke_log.txt").write_text(shown_log + "\n".join(log.lines()) + "\n", encoding="utf-8")
            except Exception:
                pass
        root.after(int(SMOKE_S * 1000), smoke_end)
    root.mainloop()
    if engine.thread.is_alive():
        engine.stop()
    return 0


if __name__ == "__main__":
    sys.exit(run_app())
