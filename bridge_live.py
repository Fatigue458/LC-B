"""Live view of the pressed wheel buttons for the Wheel buttons tab of LegendaryCard - Bridge.

ButtonWatch   runs inside the driving loop: notes every press and release of every connected controller
LivePresses   which buttons to show: short knob clicks stay visible, repeated clicks are counted
LiveDock      draws them (design by Gemini, Logs/live_buttons), and the messages while a button is being set
"""

import time
import tkinter as tk
from collections import deque

import bridge_theme as ui
import moza_osc_bridge as mb

HOLD_S = 0.9            # a short press (a knob click lasts 20-60 ms) stays on its card this long
RELEASE_S = 0.4         # a button that was held stays this long after its release
BURST_S = 1.2           # the same button again within this time counts up: x2, x3 ...
AFTERGLOW_S = 1.5       # the row in the list stays marked this long afterwards
OLD_S = 5.0             # then a line under "recent" turns grey
RECENT = 3
CARDS = 4
DEVICES_S = 3.0         # how often to look for new controllers


class ButtonWatch:
    """Presses and releases of all controllers, as (time, device id, button, down) in `events`."""

    def __init__(self):
        self.on = False                  # set by the window while the tab is visible
        self.events = deque(maxlen=400)
        self.devices = None              # DeviceInfo list; None = not looked yet
        self.state = {}                  # device id -> buttons down
        self.ignore = {}                 # device id -> buttons that were down from the start (position switches)
        self.look_at = 0.0

    def clear(self):
        """Not watching now; the next feed() starts fresh."""
        if self.state or self.devices is not None:
            for dev_id in self.state:
                self._note(dev_id, 0, time.perf_counter())       # nothing may stay "held" on the screen
            self.state, self.ignore, self.devices, self.look_at = {}, {}, None, 0.0

    def feed(self, states, now):
        """states: what the driving loop has read already ({device id: JoyState}); the others are read here."""
        if not self.on:
            self.clear()
            return
        if self.devices is None or now >= self.look_at:
            self.devices = mb.enumerate_devices(rescan=self.devices == [])
            self.look_at = now + DEVICES_S
        seen = set()
        for device in self.devices:
            state = states.get(device.id) or mb.read_joystick(device.id)
            if state is None:
                continue
            seen.add(device.id)
            if device.id not in self.state:
                self.state[device.id] = self.ignore[device.id] = state.buttons
                continue
            self.ignore[device.id] &= state.buttons
            self._note(device.id, state.buttons & ~self.ignore[device.id], now)
        for gone in set(self.state) - seen:
            self._note(gone, 0, now)
            del self.state[gone], self.ignore[gone]

    def _note(self, dev_id, buttons, now):
        old = self.state[dev_id] & ~self.ignore[dev_id]
        changed, bit = old ^ buttons, 0
        while changed >> bit:
            if changed >> bit & 1:
                self.events.append((now, dev_id, bit + 1, bool(buttons >> bit & 1)))
            bit += 1
        self.state[dev_id] = buttons | self.ignore[dev_id]


class Press:
    def __init__(self, key, now, count, order):
        self.key, self.last, self.count, self.order = key, now, count, order       # key = (device id, button)
        self.down, self.released = True, now

    def until(self):
        return max(self.last + HOLD_S, self.released + RELEASE_S)


class LivePresses:
    def __init__(self):
        self.reset()

    def reset(self):
        self.active, self.recent, self.order = {}, [], 0

    def event(self, now, dev_id, button, down):
        key = (dev_id, button)
        press = self.active.get(key)
        if not down:
            if press is not None:
                press.down, press.released = False, now
            return
        before = press or next((p for p in self.recent if p.key == key), None)
        count = before.count + 1 if before is not None and now - before.last <= BURST_S else 1
        if press is not None:
            press.down, press.last, press.count = True, now, count
            return
        self.order += 1
        self.active[key] = Press(key, now, count, self.order)
        self.recent = [p for p in self.recent if p.key != key]

    def step(self, now):
        """The presses to show as cards now, oldest first (so a card does not jump)."""
        done = sorted((p for p in self.active.values() if not p.down and now >= p.until()), key=lambda p: p.released)
        for p in done:
            del self.active[p.key]
            self.recent = [p] + self.recent[:RECENT - 1]
        return sorted(self.active.values(), key=lambda p: p.order)

    def marks(self, now):
        """{(device id, button): count} of the buttons on cards, and the set of those shortly before."""
        return ({p.key: (p.count, p.down) for p in self.active.values()},
                {p.key for p in self.recent if now - p.released < AFTERGLOW_S + HOLD_S})


def short_device(device):
    return device.name.split(" ")[0]


# colours: box, border, left bar, text of the function, other text
BOUND = ("#1b2d24", "#3da86a", "#8be8b1", "#f5ca5e", "#cccfd6")
FREE = ("#232a36", "#5d87b8", "#8ab8e8", "#9fc5f0", "#b4bccb")
PILLS = {"receiving": ("RECEIVING", "#1b3d2b", "#3da86a", "#8be8b1"), "ready": ("READY", "#222b36", "#4f6b8a", "#a9c4e0"),
         "none": ("NO DEVICE", "#3b1f22", "#c94a4a", "#f29b9b"), "wait": ("WAITING", "#3d2f17", "#d99b2e", "#f5cb78"),
         "saved": ("SAVED", "#1b3d2b", "#3da86a", "#8be8b1"), "kept": ("NOT CHANGED", "#2d303a", "#7a8090", "#c8ccd8")}
NOTES = {"wait": ("#2e2619", "#d99b2e", "#f5cb78", "#fff2d6", "#d9be8a"),
         "saved": ("#1b2d24", "#3da86a", "#8be8b1", "#dff7e8", "#8be8b1"),
         "kept": ("#252730", "#7a8090", "#a4aab8", "#e2e5ed", "#9aa0b0")}
FREE_TEXT = "Free - no function"


class LiveDock(tk.Canvas):
    """The strip under the list: pressed buttons, recent ones, and the messages while a button is being set."""
    HEIGHT = 112

    def __init__(self, parent, cancel):
        super().__init__(parent, height=self.HEIGHT, bg=ui.STRIP, bd=0, highlightthickness=0)
        self.presses = LivePresses()
        self.note, self.note_until, self.shown = None, 0.0, None
        self.cancel = ui.Button(self, "Cancel", cancel, "gold")
        self.bind("<Configure>", lambda _e: self.redraw(force=True))
        self.devices, self.names = None, {}

    # -- messages
    def wait_for(self, label):
        self.note, self.note_until = ("wait", "Press the wheel button for: %s" % label,
                                      "Or turn the knob / push the switch. Cancel or Esc keeps it as it was."), 1e12
        self.redraw()

    def result(self, good, text, detail=""):
        self.note = ("saved" if good else "kept", text, detail)
        self.note_until = time.perf_counter() + (2.5 if good else 2.0)
        self.redraw()

    # -- live view
    def update_presses(self, watch, names):
        """Once per window tick. names: {(device id, button): function}."""
        while watch.events:
            self.presses.event(*watch.events.popleft())
        self.devices = watch.devices
        if watch.devices:                # unplugged: keep the names for the recent ones
            self.names = names
        if self.note is not None and time.perf_counter() > self.note_until:
            self.note = None
        self.redraw()

    def redraw(self, force=False):
        now = time.perf_counter()
        ops = self._ops(now, self.winfo_width(), self.presses.step(now))
        if ops == self.shown and not force:
            return
        self.shown = ops
        self.delete("all")
        for op in ops:
            if op[0] == "box":
                _, x, y, w, h, fill, edge, bw = op
                self.create_rectangle(x, y, x + w, y + h, fill=edge or fill, width=0)
                if edge:
                    self.create_rectangle(x + bw, y + bw, x + w - bw, y + h - bw, fill=fill, width=0)
            else:
                _, x, y, text, f, fill, anchor = op
                self.create_text(x, y, text=text, font=ui.font(*f), fill=fill, anchor=anchor)
        if self.note is not None and self.note[0] == "wait":
            self.cancel.place(relx=1, x=-132, y=47, width=106, height=38)
        else:
            self.cancel.place_forget()

    def _ops(self, now, width, active):
        ops = []

        def box(x, y, w, h, fill, edge=None, bw=1):
            ops.append(("box", x, y, w, h, fill, edge, bw))

        def text(x, y, value, f, fill, room=0, anchor="w"):
            ops.append(("text", x, y, ui.shorten(value, ui.font(*f), room) if room else value, f, fill, anchor))

        small, semi, mono = ("text", 12), ("text", 12, True), ("mono", 12)
        kind = self.note[0] if self.note else "none" if self.devices == [] else "receiving" if active else "ready"
        word, fill, edge, fg = PILLS[kind]
        box(0, 0, width, self.HEIGHT, ui.STRIP, ui.GOLD_DARK)
        box(1, 1, 4, self.HEIGHT - 2, edge)
        box(5, 1, width - 6, 22, ui.DEEP)
        text(14, 12, "LIVE WHEEL INPUT", ("ui", 12), ui.GOLD_TEXT)
        pill_w = ui.font(*semi).measure(word) + 18
        box(134, 3, pill_w, 18, fill, edge)
        text(134 + pill_w // 2, 12, word, semi, fg, anchor="center")
        split = width - 302                       # left edge of the "recent" column
        if self.note:
            fill, edge, bar, fg, fg2 = NOTES[kind]
            box(10, 28, width - 20, 76, fill, edge, 2)
            box(10, 28, 5, 76, bar)
            room = width - (190 if kind == "wait" else 60)
            text(28, 52 if self.note[2] else 66, self.note[1], ("text", 18, True), fg, room)
            if self.note[2]:
                text(28, 81, self.note[2], small, fg2, room)
            return ops

        hidden = len(active) - CARDS
        text(134 + pill_w + 10, 12, "%d pressed%s" % (len(active), ", +%d more" % hidden if hidden > 0 else "") if active
             else "" if kind == "none" else "waiting for a press", small, ui.LABEL if active else ui.MUTED)
        text(split, 12, "RECENT", ("ui", 12), ui.MUTED)
        text(width - 12, 12, ui.shorten(" / ".join(short_device(d) for d in self.devices or ()), ui.font(*mono), 210),
             mono, ui.MUTED, anchor="e")
        zone = split - 20                         # 10 px in front, 10 px behind
        if not active:
            if kind == "none":
                box(10, 28, zone, 76, "#2a1e20", "#8a3b3b")
                box(10, 28, 4, 76, "#c94a4a")
                text(26, 53, "No wheel or button box found", ("text", 15, True), "#f2b5b5", zone - 30)
                text(26, 78, "Switch it on and plug it in: it shows up here by itself.", small, "#c79999", zone - 30)
            else:
                box(10, 28, zone, 76, "#1f2128", "#363a47")
                text(26, 53, "Press a button or turn a knob on your wheel", ("text", 15, True), "#c8ccd8", zone - 30)
                text(26, 78, "Green: has a function.   Blue: still free.", small, ui.MUTED, zone - 30)
        card_w = (zone - 12) // 2
        compact = len(active) > 2
        for i, p in enumerate(active[:CARDS]):
            name = self.names.get(p.key)
            fill, edge, bar, fg, fg2 = BOUND if name else FREE
            x, y = 10 + i % 2 * (card_w + 12), 28 + i // 2 * 40
            h = 36 if compact else 76
            number = mb.button_name(p.key[1]).upper()
            many = "x%s" % (p.count if p.count < 100 else "99+") if p.count > 1 else ""
            state = "HELD" if p.down else "CLICK"
            box(x, y, card_w, h, fill, edge, 1 if compact else 2)
            box(x, y, 4 if compact else 5, h, bar)
            left = 1.0 if p.down else max(0.0, min(1.0, (p.until() - now) / HOLD_S))
            box(x + 5, y + h - 4, round((card_w - 7) * left), 3, bar)
            if compact:
                text(x + 13, y + 16, number, ("ui", 15), ui.WHITE)
                text(x + 118, y + 16, name or FREE_TEXT, ("text", 13, True), fg, card_w - 118 - 48)
                text(x + card_w - 8, y + 16, many or state, ("ui", 14) if many else semi, ui.WHITE if many else bar, anchor="e")
                continue
            text(x + 14, y + 18, number, ("ui", 22), ui.WHITE)
            text(x + 14, y + 41, name or FREE_TEXT, ("text", 16, True), fg, card_w - 24 - (60 if many else 0))
            device = next((d.name for d in self.devices or () if d.id == p.key[0]), "")
            text(x + 14, y + 60, device, small, fg2, card_w - 28)
            box(x + card_w - 62, y + 8, 52, 18, ui.DEEP, edge)
            text(x + card_w - 36, y + 17, state, semi, bar, anchor="center")
            if many:
                text(x + card_w - 10, y + 42, many, ("ui", 20), ui.GOLD_LIGHT, anchor="e")
        for i in range(RECENT):
            y = 28 + 26 * i
            if i >= len(self.presses.recent):
                box(split, y, 292, 23, "#1f2027", "#292b34")
                continue
            p = self.presses.recent[i]
            name, age = self.names.get(p.key), int(now - p.released)
            if age >= OLD_S:
                fill, edge, bar, fg, fg1 = "#1f2027", "#2d303b", "#4a4e5c", "#8b909e", "#999ca6"
            else:
                fill, edge, bar, fg, fg1 = (BOUND if name else FREE)[:4] + (ui.WHITE,)
            box(split, y, 292, 23, fill, edge)
            box(split, y, 3, 23, bar)
            number = mb.button_name(p.key[1])
            text(split + 9, y + 12, number[:1].upper() + number[1:], ("ui", 12), fg1)
            text(split + 84, y + 12, (name or FREE_TEXT) + ("  x%d" % p.count if p.count > 1 else ""), small, fg, 162)
            text(split + 286, y + 12, "%d s" % age if age < 60 else ">60 s", mono, ui.MUTED, anchor="e")
        return ops
