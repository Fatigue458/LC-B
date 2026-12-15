"""Tests of the live button view with a pretend wheel (no controller, no VRChat):  python test_live_buttons.py [picture folder]"""
import ctypes
import os
import sys
import time
from pathlib import Path

os.environ["MOZA_BRIDGE_SMOKE"] = "60"
import bridge_live as live
import moza_bridge_app as app
import moza_osc_bridge as mb

PICTURES = Path(sys.argv[1]) if len(sys.argv) > 1 else None
WHEEL = mb.DeviceInfo(0, "Simagic Zeus Formula Steering Wheel", 0x3670, 0x0804, 2, 120, (True,) * 6, ((0, 65535),) * 6)
BASE = mb.DeviceInfo(1, "MOZA R9 Base", 0x346E, 2, 6, 128, (True,) * 6, ((0, 65535),) * 6)
down = {0: set(), 1: {99}}          # 99: a position switch that is always on
plugged = [WHEEL, BASE]
bad = 0


def check(name, ok):
    global bad
    bad += not ok
    print("  %s    %s" % ("ok " if ok else "BAD", name), flush=True)


mb.enumerate_devices = lambda rescan=False: list(plugged)
mb.read_joystick = lambda d: mb.JoyState((32767, 0, 0, 0, 0, 0), sum(1 << b - 1 for b in down[d]), mb.JOY_POV_CENTERED) \
    if any(p.id == d for p in plugged) else None


def logic():
    w, p = live.ButtonWatch(), live.LivePresses()
    w.on = True

    def feed(t):
        w.feed({}, t)
        while w.events:
            p.event(*w.events.popleft())
        return [(x.key[1], x.count, x.down) for x in p.step(t)]

    check("a switch that is always on is not shown", feed(0) == [])
    down[0].add(37)
    feed(.01)
    down[0].clear()
    feed(.03)
    check("a knob click of 20 ms stays visible", feed(.8) == [(37, 1, False)])
    for i in range(4):
        down[0].add(37)
        feed(.85 + i / 10)
        down[0].clear()
        shown = feed(.88 + i / 10)
    check("more clicks are counted", shown == [(37, 5, False)])
    check("then it moves to recent", feed(3) == [] and [x.key for x in p.recent] == [(0, 37)])
    down[0].add(37)
    check("later it starts at 1 again", feed(6) == [(37, 1, True)] and p.recent == [])
    check("a held button stays", feed(30) == [(37, 1, True)])
    down[1].discard(99)
    feed(30.1)
    down[1].add(99)
    check("a position switch shows up when it is moved", feed(30.2) == [(37, 1, True), (99, 1, True)])
    plugged.remove(BASE)
    check("an unplugged device lets go", [x[2] for x in feed(30.3)] == [True, False])
    w.clear()
    while w.events:
        p.event(*w.events.popleft())
    check("nothing stays held when the app stops looking", not any(x.down for x in p.active.values()))
    plugged.append(BASE)
    down[0].clear()


logic()


# ---- the real window, invisible
ref = {"name": WHEEL.name, "vid": WHEEL.vid, "pid": WHEEL.pid, "id": 0}
keys = dict(reset_to_pit=10, exit_car=1, seat_up=47, seat_down=45, seat_forward=44, seat_back=46, tc_long_up=29, tc_long_down=28,
            tc_lat_up=36, tc_lat_down=35, tc_power_up=39, tc_power_down=40, arb_front_up=12, arb_front_down=11, arb_rear_up=4,
            arb_rear_down=3, bias_up=37, bias_down=38, abs_up=26, abs_down=25, flash=7, pit_limiter=17)
config = app.load_or_default(Path("does not exist"))
config["bindings"].update(upshift={"device": ref, "button": 13}, downshift={"device": ref, "button": 14})
config["commands"] = {k: {"device": dict(ref), "button": b} for k, b in keys.items()}
app.load_or_default = lambda path: config

import tkinter as tk

Tk = tk.Tk
user, gdi = ctypes.windll.user32, ctypes.windll.gdi32


def find(widget, kind):
    for c in widget.winfo_children():
        if isinstance(c, kind):
            yield c
        yield from find(c, kind)


def picture(root, name):
    if PICTURES is None:
        return
    from PIL import Image
    root.update()
    w, h = root.winfo_width(), root.winfo_height()
    for f, a, r in ((user.GetDC, [ctypes.c_void_p], ctypes.c_void_p), (gdi.CreateCompatibleDC, [ctypes.c_void_p], ctypes.c_void_p),
                    (gdi.CreateCompatibleBitmap, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int], ctypes.c_void_p),
                    (gdi.SelectObject, [ctypes.c_void_p] * 2, ctypes.c_void_p),
                    (user.PrintWindow, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint], ctypes.c_int),
                    (gdi.GetBitmapBits, [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p], ctypes.c_long)):
        f.argtypes, f.restype = a, r
    hwnd = root.winfo_id()
    screen = user.GetDC(None)
    dc = gdi.CreateCompatibleDC(screen)
    bmp = gdi.CreateCompatibleBitmap(screen, w, h)
    gdi.SelectObject(dc, bmp)
    user.PrintWindow(hwnd, dc, 2)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi.GetBitmapBits(bmp, len(buf), buf)
    Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1).save(PICTURES / name)


class TestTk(Tk):
    def __init__(self):
        super().__init__()
        self.attributes("-alpha", 0.0)          # invisible: Windows does not paint windows outside the screen
        self.after(50, self.lower)
        self.after(1200, lambda: self.play(script(self)))

    def play(self, steps):
        try:
            wait = next(steps)
        except StopIteration:
            self.event_generate("<<Done>>")
            self.tk.call("wm", "protocol", self._w, "WM_DELETE_WINDOW")
            self.eval(self.protocol("WM_DELETE_WINDOW"))
            return
        except Exception:
            import traceback
            traceback.print_exc(file=sys.__stdout__)
            check("the test script ran to its end", False)
            self.eval(self.protocol("WM_DELETE_WINDOW"))
            return
        self.after(int(wait * 1000), lambda: self.play(steps))


def words(dock):
    return [op[3] for op in dock.shown if op[0] == "text"]


def click(button, secs=.03):
    down[0].add(button)
    yield secs
    down[0].discard(button)
    yield .12


def script(root):
    out = sys.__stdout__
    sys.stdout = out
    tabs = [t for t in find(root, app_ui._Tab)]
    next(t for t in tabs if "button" in t.text.lower()).event_generate("<ButtonPress-1>")
    yield .5
    dock = next(find(root, live.LiveDock))
    check("the empty view invites to press something", "Press a button or turn a knob on your wheel" in words(dock))
    picture(root, "empty.png")
    yield from click(45)
    yield 1.2
    yield from click(22)
    yield 1.2
    down[0].add(13)
    yield .1
    for _ in range(3):
        yield from click(37)
    check("a held paddle and a turned knob are shown with their functions",
          all(x in words(dock) for x in ("BUTTON 13", "Upshift", "HELD", "BUTTON 37", "x3")) and
          any(x.startswith("Brake bias +") for x in words(dock)))
    check("a button without a function says so", "Free - no function" in words(dock) and "Button 22" in words(dock))
    picture(root, "pressed.png")
    down[0].add(22)
    down[0].add(26)
    yield .2
    picture(root, "four.png")
    check("four at once", sum(x.startswith("BUTTON ") for x in words(dock)) == 4)
    down[0].add(5)
    yield .2
    check("a fifth is counted", any("+1 more" in x for x in words(dock)))
    down[0].clear()
    yield 1.5
    row_set = [b for b in find(root, app_ui.Button) if b.text == "Set" and b.master.winfo_ismapped()][-1]
    down[0].add(8)
    yield .2
    row_set.invoke()
    yield .5
    check("Set shows the question", any(x.startswith("Press the wheel button for:") for x in words(dock)))
    picture(root, "set.png")
    root.event_generate("<Escape>")
    yield .5
    check("Esc keeps it", any("not changed" in x for x in words(dock)))
    down[0].clear()
    yield 2.2
    check("nothing is stuck", "HELD" not in words(dock))
    row_set.invoke()
    yield .7
    yield from click(21, .1)
    yield .4
    check("a new button is saved", any("button 21 saved" in x for x in words(dock)) and config["commands"]["pit_limiter"]["button"] == 21)
    picture(root, "saved.png")
    yield 2.6
    yield from click(21)
    check("and lights up with its function", "Pit limiter on / off" in words(dock))
    plugged.clear()
    yield 3.5
    check("no controller", "No wheel or button box found" in words(dock))
    check("the recent ones keep their names", "Pit limiter on / off" in words(dock))
    picture(root, "none.png")
    plugged.extend([WHEEL, BASE])
    yield 3.5
    root.geometry("1400x740")
    yield .4
    down[0].add(37)
    yield .3
    picture(root, "wide.png")
    down[0].clear()
    other = next(t for t in tabs if "log" in t.text.lower())
    other.event_generate("<ButtonPress-1>")
    yield .3
    check("other tabs: it does not look at the buttons", not dock.presses.active)


import bridge_theme as app_ui

tk.Tk = TestTk
app.run_app()
sys.stdout = sys.__stdout__
print("%d BAD" % bad if bad else "ALL LIVE BUTTON TESTS PASSED")
sys.exit(bool(bad))
