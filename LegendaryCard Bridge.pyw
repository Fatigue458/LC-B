"""Double-click to start LegendaryCard - Bridge in ONE window (no console).

Uses the force feedback libraries from the .venv folder next to this file when they are there
("Start LegendaryCard Bridge.bat" installs them on its first run); without them everything else still works.
"""
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)
SITE = os.path.join(HERE, ".venv", "Lib", "site-packages")
if os.path.isdir(SITE):
    sys.path.insert(1, SITE)

try:
    import moza_bridge_app
    sys.exit(moza_bridge_app.run_app())
except SystemExit:
    raise
except Exception:
    err = traceback.format_exc()
    try:
        with open(os.path.join(HERE, "moza_bridge_crash.txt"), "w", encoding="utf-8") as f:
            f.write(err)
        import tkinter
        from tkinter import messagebox
        r = tkinter.Tk()
        r.withdraw()
        messagebox.showerror("LegendaryCard - Bridge", "The bridge could not start:\n\n" + err[-1500:])
    except Exception:
        pass
    sys.exit(1)
