"""Tests that the app can only be open once (test mode, the real app is not touched):
   python test_only_copy.py [path of the built exe]"""
import ctypes
import os
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path

import moza_bridge_app as app

HERE = Path(__file__).resolve().parent
CMD = [sys.argv[1]] if len(sys.argv) > 1 else [sys.executable, str(HERE / "moza_bridge_app.py")]
TITLE = app.APP_TITLE + " (test)"
user = app.OnlyCopy("LegendaryCard - Bridge test script").user
bad = 0


def check(name, ok):
    global bad
    bad += not ok
    print("  %s    %s" % ("ok " if ok else "BAD", name), flush=True)


def start(seconds=40):
    return subprocess.Popen(CMD, env=dict(os.environ, MOZA_BRIDGE_SMOKE=str(seconds)))


def until(what, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return True
        time.sleep(0.1)
    return False


def window():
    return user.FindWindowW("TkTopLevel", TITLE)


def close():
    user.PostMessageW(ctypes.c_void_p(window()), 0x10, None, None)


a = start()
check("the first copy opens", until(window))
first = window()
user.ShowWindow(first, 6)
until(lambda: user.IsIconic(first), 3)
b = start()
check("a second copy closes again by itself", until(lambda: b.poll() is not None) and a.poll() is None)
check("and shows the open window, also when it was minimised", window() == first and not user.IsIconic(first))

close()
c = start()                                    # like the Restart button: the old copy is still ending
check("a copy started while the old one is closing opens", until(lambda: a.poll() is not None) and until(window) and c.poll() is None)
subprocess.run(["taskkill", "/PID", str(c.pid), "/T", "/F"], capture_output=True)
d, e = start(), start()
check("after a crash, two copies started at the same moment: one opens",
      until(window) and until(lambda: (d.poll() is None) != (e.poll() is None)))
time.sleep(2)
check("and stays open", (d.poll() is None) != (e.poll() is None))
close()
check("it closes normally", until(lambda: d.poll() is not None and e.poll() is not None))

root = tk.Tk()                                 # an older version: the same window, but no mutex
root.title("LegendaryCard - Bridge old one (test)")
root.update()
check("an older version that is open counts too", not app.OnlyCopy("LegendaryCard - Bridge old one (test)").start())
root.destroy()
for p in (a, b, c, d, e):
    if p.poll() is None:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
print("%d BAD" % bad if bad else "ALL ONLY-ONE-COPY TESTS PASSED")
sys.exit(bool(bad))
