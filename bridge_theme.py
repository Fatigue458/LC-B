"""The look of the LegendaryCard - Bridge window: colours, fonts and drawn controls (plain tkinter, no extra library).

Design by Gemini (tools/bridge_ui/design.html and tokens.json): the calm dark slate of a racing-sim menu inside the
gold foil frame of a legendary card. All sizes are pixels of that design (1000 x 740). Nothing in here knows about
the bridge itself: moza_bridge_app.py builds the window from these parts.
"""

import tkinter as tk
from tkinter import font as tkfont

from bridge_art import ART

SCREEN, HEADER, STRIP, BAND, DEEP = "#16161a", "#202127", "#25262d", "#292a30", "#1d1e24"
ROW, STAT, CARD, LOG_BG = "#2e2f37", "#2b2c34", "#3c3d46", "#1b1c22"
WHITE, LABEL, MUTED, GREY_EDGE = "#f0f0eb", "#cccfd6", "#999ca6", "#666875"
GOLD, GOLD_EDGE, GOLD_TEXT, GOLD_LIGHT, GOLD_DARK = "#e8b53e", "#d99b2e", "#f0c24b", "#f5ca5e", "#7d5b22"
OK_TEXT, WARN_TEXT, ERR_TEXT, WAIT_TEXT = "#8be8b1", "#ffb966", "#ff7a7e", "#e8d49e"

BUTTONS = {     # kind: state: (fill, top, right, bottom, left, text)
    "primary": {"normal": ("#e2ac34", "#fff2c2", "#c47a1e", "#8a4f10", "#f5ca5e", "#16161a"),
                "hover": ("#f0be4a", "#fff8db", "#fff2c2", "#a66316", "#fff2c2", "#16161a"),
                "pressed": ("#c78e22", "#8a4f10", "#c47a1e", "#e8b53e", "#c47a1e", "#16161a"),
                "disabled": ("#36332c", "#454137", "#4d483c", "#25231f", "#4d483c", "#8f929d")},
    "normal": {"normal": ("#3c3d46", "#585a66", "#4a4c58", "#25262d", "#525461", "#f0f0eb"),
               "hover": ("#474954", "#c4902e", "#c4902e", "#292a30", "#c4902e", "#f0f0eb"),
               "pressed": ("#2e2f37", "#202127", "#d99b2e", "#4a4c58", "#d99b2e", "#f0c24b"),
               "disabled": ("#25262d", "#363740", "#32333b", "#1d1e24", "#32333b", "#8f929d")},
    "small": {"normal": ("#3c3d46", "#555763", "#555763", "#25262d", "#555763", "#f0f0eb"),
              "hover": ("#484a55", "#d99b2e", "#d99b2e", "#d99b2e", "#d99b2e", "#f0f0eb"),
              "pressed": ("#2d2e36", "#f0c24b", "#f0c24b", "#f0c24b", "#f0c24b", "#f0c24b"),
              "disabled": ("#23242b", "#33343d", "#33343d", "#33343d", "#33343d", "#8f929d")},
}
BUTTONS["gold"] = dict(BUTTONS["normal"], normal=("#3c3d46", "#c4902e", "#c4902e", "#7d5b22", "#c4902e", "#f0f0eb"))
BUTTONS["small_gold"] = dict(BUTTONS["small"], normal=("#3c3d46",) + ("#b88628",) * 4 + ("#f0f0eb",))
EDGE_W = {"primary": (2, 2), "normal": (1, 2), "gold": (1, 2), "small": (1, 1), "small_gold": (1, 1)}    # top, bottom

BADGES = {"ok": ("#1b2d24", "#3da86a", "#4cd985", OK_TEXT), "waiting": ("#2a2824", "#9e844a", "#e8b84b", WAIT_TEXT),
          "warning": ("#352316", "#d9791e", "#f59b32", WARN_TEXT), "error": ("#36171a", "#db171c", "#ff474c", ERR_TEXT)}

# gold foil profile of the window frame and of the card, from the outer to the inner edge: (position, colour)
WIN_FOIL = ((0, "#4d2b08"), (.18, "#c47a1e"), (.42, "#fff2c2"), (.60, "#e8b53e"), (.86, "#8a4f10"), (1, "#381f06"))
CARD_FOIL = ((0, "#5e350a"), (.25, "#d99b2e"), (.45, "#fff2c2"), (.68, "#c47a1e"), (1, "#4d2b08"))

_fonts, _images = {}, {}


def font(name, px, bold=False):
    """name: 'ui' (Bahnschrift SemiBold), 'text' (Segoe UI), 'mono' (Consolas); px = pixel size."""
    key = (name, px, bold)
    if key not in _fonts:
        family = {"ui": "Bahnschrift SemiBold", "text": "Segoe UI Semibold" if bold else "Segoe UI",
                  "mono": "Consolas"}[name]
        _fonts[key] = tkfont.Font(family=family, size=-px, weight="bold" if bold and name == "mono" else "normal")
    return _fonts[key]


def art(key):
    if key not in _images:
        _images[key] = tk.PhotoImage(data=ART[key])
    return _images[key]


def _mix(stops, t):
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        if t <= p1:
            f = (t - p0) / (p1 - p0)
            a, b = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (c0, c1))
            return "#%02x%02x%02x" % tuple(round(x + (y - x) * f) for x, y in zip(a, b))
    return stops[-1][1]


def foil_edges(parent, stops, width):
    """Four metal edges around `parent` that follow its size."""
    colours = [_mix(stops, (i + .5) / width) for i in range(width)]
    for side in ("top", "bottom", "left", "right"):
        row = colours if side in ("top", "left") else colours[::-1]
        if side in ("top", "bottom"):
            small = tk.PhotoImage(width=1, height=width)
            small.put(" ".join("{%s}" % c for c in row))
            img = small.zoom(4000, 1)
        else:
            small = tk.PhotoImage(width=width, height=1)
            small.put("{%s}" % " ".join(row))
            img = small.zoom(1, 4000)
        _images["edge%s%s" % (parent, side)] = img
        lab = tk.Label(parent, image=img, bd=0, padx=0, pady=0, anchor="nw")
        if side in ("top", "bottom"):
            far = side == "bottom"
            lab.place(x=0, rely=int(far), y=-width if far else 0, relwidth=1, height=width)
        else:
            far = side == "right"
            lab.place(relx=int(far), x=-width if far else 0, y=0, relheight=1, width=width)


def foil_corners(parent, prefix, size):
    for key, kw in (("tl", {}), ("tr", {"relx": 1, "x": -size}), ("bl", {"rely": 1, "y": -size}),
                    ("br", {"relx": 1, "x": -size, "rely": 1, "y": -size})):
        lab = tk.Label(parent, image=art(prefix + key), bd=0, padx=0, pady=0)
        lab.place(width=size, height=size, **kw)
        lab.lift()


def smooth_dot(size, colour, bg):
    """A round dot with soft edges (circles on a tkinter canvas are jagged)."""
    img, r, n = tk.PhotoImage(width=size, height=size), size / 2, 4
    for y in range(size):
        for x in range(size):
            inside = sum(((x + (i + .5) / n - r) ** 2 + (y + (j + .5) / n - r) ** 2) <= r * r
                         for i in range(n) for j in range(n))
            img.put(_mix(((0, bg), (1, colour)), inside / (n * n)), (x, y))
    return img


def picture(parent, key, **place):
    lab = tk.Label(parent, image=art(key), bg=parent["bg"], bd=0, padx=0, pady=0)
    lab.place(**place)
    return lab


def box(parent, bg, left=None, left_w=3, border=None, **place):
    """A flat slab; `left` = colour of the strip on its left side, `border` = 1 px outline."""
    f = tk.Frame(parent, bg=bg, bd=0, highlightthickness=1 if border else 0, highlightbackground=border or bg,
                 highlightcolor=border or bg)
    if left:
        f.strip = tk.Frame(f, bg=left, bd=0)
        f.strip.place(x=0, y=0, width=left_w, relheight=1)
    if place:
        f.place(**place)
    return f


def label(parent, text="", f=None, fg=LABEL, bg=None, **kw):
    kw["textvariable" if isinstance(text, tk.Variable) else "text"] = text
    return tk.Label(parent, font=f or font("text", 13), fg=fg, bg=bg or parent["bg"], bd=0, padx=0, pady=0,
                    highlightthickness=0, **kw)


def spaced_text(canvas, x, y, text, f, fill, spacing, anchor="w"):
    """Text with letter spacing (tkinter has none). Returns its width."""
    total = f.measure(text) + spacing * len(text)
    x -= {"w": 0, "center": total / 2, "e": total}[anchor]
    for i, ch in enumerate(text):
        if ch != " ":
            canvas.create_text(round(x + f.measure(text[:i + 1]) - f.measure(ch) + spacing * i), y, text=ch, font=f,
                               fill=fill, anchor="w")
    return total


def caps(parent, text, fg=LABEL, px=12, spacing=1.3):
    """A fixed heading in spaced capitals."""
    f, text = font("ui", px), text.upper()
    c = tk.Canvas(parent, width=int(f.measure(text) + spacing * len(text)) + 2, height=18, bg=parent["bg"], bd=0,
                  highlightthickness=0)
    spaced_text(c, 0, 9, text, f, fg, spacing)
    return c


def title_strip(parent, text, height=28, **place):
    s = box(parent, STRIP, left=GOLD_EDGE, height=height, **place)
    caps(s, text).place(x=17 if height > 24 else 15, y=(height - 18) // 2)
    return s


def shorten(text, f, width):
    if f.measure(text) <= width:
        return text
    while text and f.measure(text + "...") > width:
        text = text[:-1]
    return text.rstrip() + "..."


def wrapped_lines(text, f, width):
    """How many lines a tk.Label needs for `text` at this wraplength."""
    lines = 0
    for part in text.split("\n"):
        lines += 1
        line = ""
        for word in part.split(" "):
            trial = line + " " + word if line else word
            if line and f.measure(trial) > width:
                lines += 1
                line = word
            else:
                line = trial
            if f.measure(line) > width:
                lines += f.measure(line) // max(1, width)
    return lines


class FitLabel(tk.Label):
    """A text that takes the first of its fonts with which it fits into its box (with line breaks)."""

    def __init__(self, parent, fonts, fg):
        super().__init__(parent, fg=fg, bg=parent["bg"], bd=0, padx=0, pady=0, anchor="w", justify="left", font=fonts[0])
        self.fonts, self.value = fonts, ""
        self.bind("<Configure>", lambda _e: self.fit())

    def set(self, text):
        if text != self.value:
            self.value = text
            self.fit()

    def get(self):
        return self.value

    def fit(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            self.configure(text=self.value)
            return
        f = next((f for f in self.fonts if wrapped_lines(self.value, f, w) * f.metrics("linespace") <= h), self.fonts[-1])
        self.configure(text=self.value, font=f, wraplength=w)


class Control(tk.Canvas):
    """Base of the drawn controls: hover / pressed / disabled / keyboard focus."""

    def __init__(self, parent, width, height, bg=None):
        super().__init__(parent, width=width, height=height, bg=bg or parent["bg"], bd=0, highlightthickness=0,
                         takefocus=1)
        self.hover = self.down = self.disabled = self.focused = False
        self.bind("<Enter>", lambda _e: self.flag("hover", True))
        self.bind("<Leave>", lambda _e: self.flag("hover", False))
        self.bind("<FocusIn>", lambda _e: self.flag("focused", True))
        self.bind("<FocusOut>", lambda _e: self.flag("focused", False))
        self.bind("<Configure>", lambda _e: self.redraw())

    def flag(self, name, value):
        if getattr(self, name) != value:
            setattr(self, name, value)
            self.redraw()

    def state(self, spec):
        """Same call as on ttk widgets: ["disabled"] or ["!disabled"]."""
        disabled = "disabled" in spec
        if disabled != self.disabled:
            self.disabled, self.down = disabled, False
            self.configure(takefocus=0 if disabled else 1)
            self.redraw()

    def redraw(self):
        raise NotImplementedError


class Button(Control):
    def __init__(self, parent, text, command, kind="normal", width=78, height=30, f=None):
        super().__init__(parent, width, height)
        self.text, self.command, self.kind = text, command, kind
        self.f = f or font("ui", 12 if kind.startswith("small") else 13)
        self.bind("<ButtonPress-1>", lambda _e: self.flag("down", not self.disabled))
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<space>", lambda _e: self.invoke())
        self.bind("<Return>", lambda _e: self.invoke())

    def release(self, event):
        fire = self.down and 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        self.flag("down", False)
        if fire:
            self.invoke()

    def invoke(self):
        if not self.disabled:
            self.command()

    def set_kind(self, kind):
        self.flag("kind", kind)

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        pressed = self.down and self.hover
        look = "disabled" if self.disabled else "pressed" if pressed else "hover" if self.hover else "normal"
        fill, top, right, bottom, left, fg = BUTTONS[self.kind][look]
        tw, bw = EDGE_W[self.kind]
        if self.focused and not self.disabled:
            top = right = bottom = left = WHITE if self.kind == "primary" else GOLD_TEXT
        self.create_rectangle(0, 0, w, h, fill=fill, width=0)
        self.create_rectangle(0, 0, 1, h, fill=left, width=0)
        self.create_rectangle(w - 1, 0, w, h, fill=right, width=0)
        self.create_rectangle(0, 0, w, tw, fill=top, width=0)
        self.create_rectangle(0, h - bw, w, h, fill=bottom, width=0)
        spaced_text(self, w / 2 + .25, h / 2 - bw + 1 + (1 if pressed else 0), self.text, self.f, fg, .5, anchor="center")


class CheckBox(tk.Frame):
    """Box and text; `variable` is a BooleanVar, `command` is called after a click like on a ttk.Checkbutton."""

    def __init__(self, parent, text, variable, command, wraplength=0):
        super().__init__(parent, bg=parent["bg"], bd=0)
        self.variable, self.command = variable, command
        self.text = label(self, text, justify="left", wraplength=wraplength)
        self.box = _Box(self)
        self.box.pack(side="left", anchor="n", pady=(1, 0))
        self.text.pack(side="left", padx=(10, 0))
        self.text.bind("<Enter>", lambda _e: self.box.flag("hover", True))
        self.text.bind("<Leave>", lambda _e: self.box.flag("hover", False))
        self.text.bind("<ButtonRelease-1>", self.box.click)
        variable.trace_add("write", lambda *_a: self.box.redraw())


class _Box(Control):
    def __init__(self, owner):
        self.owner = owner
        super().__init__(owner, 18, 18)
        self.bind("<ButtonRelease-1>", self.click)
        self.bind("<space>", lambda _e: self.toggle())

    def click(self, event):
        if 0 <= event.x < event.widget.winfo_width() and 0 <= event.y < event.widget.winfo_height():
            self.toggle()

    def toggle(self):
        self.owner.variable.set(not self.owner.variable.get())
        self.owner.command()

    def redraw(self):
        on, hot = bool(self.owner.variable.get()), self.hover or self.focused
        if on:
            fill = GOLD_LIGHT if self.hover else GOLD
            top, right, bottom, left = (WHITE,) * 4 if self.focused else ("#fff2c2", "#c47a1e", "#8a4f10", GOLD_LIGHT)
        else:
            fill = "#262730" if self.hover else DEEP
            top = right = bottom = left = GOLD_TEXT if self.focused else GOLD_EDGE if hot else GREY_EDGE
        self.delete("all")
        self.create_rectangle(0, 0, 18, 18, fill=fill, width=0)
        self.create_rectangle(0, 0, 1, 18, fill=left, width=0)
        self.create_rectangle(17, 0, 18, 18, fill=right, width=0)
        self.create_rectangle(0, 0, 18, 1, fill=top, width=0)
        self.create_rectangle(0, 17, 18, 18, fill=bottom, width=0)
        if on:
            self.create_image(3, 3, image=art("check"), anchor="nw")
        self.owner.text.configure(fg=WHITE if on or hot else LABEL)


class Slider(Control):
    """Thin bar with a round knob. The bar starts PAD pixels inside, so the knob has room at both ends."""
    PAD = 8

    def __init__(self, parent, variable, lo, hi, command, small=False):
        super().__init__(parent, 200, 16 if small else 18)
        self.variable, self.lo, self.hi, self.command = variable, float(lo), float(hi), command
        self.knob, self.grab = art("knob_small" if small else "knob"), 0
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", lambda _e: self.flag("down", False))
        step = 1.0 if hi - lo >= 15 else .05
        for key, d in (("<Left>", -step), ("<Down>", -step), ("<Right>", step), ("<Up>", step)):
            self.bind(key, lambda _e, dd=d: self.put(self.variable.get() + dd))
        variable.trace_add("write", lambda *_a: self.redraw())

    def knob_x(self):
        f = (self.variable.get() - self.lo) / (self.hi - self.lo)
        return self.PAD + min(1.0, max(0.0, f)) * (self.winfo_width() - 2 * self.PAD)

    def put(self, value):
        value = min(self.hi, max(self.lo, value))
        if value != self.variable.get():
            self.variable.set(value)
            self.command(value)

    def press(self, event):
        x = self.knob_x()
        on_knob = abs(event.x - x) <= 9
        self.grab = event.x - x if on_knob else 0          # taking hold of the knob does not move it
        self.flag("down", True)
        if not on_knob:
            self.drag(event)

    def drag(self, event):
        if self.down:
            span = max(1, self.winfo_width() - 2 * self.PAD)
            self.put(self.lo + (event.x - self.grab - self.PAD) / span * (self.hi - self.lo))

    def redraw(self):
        self.delete("all")
        w, y, x = self.winfo_width(), self.winfo_height() // 2, self.knob_x()
        edge = GOLD_TEXT if self.focused else GOLD_DARK if self.down else "#626573" if self.hover else "#454652"
        fill = GOLD_LIGHT if self.down else GOLD if self.hover or self.focused else GOLD_EDGE
        self.create_rectangle(self.PAD, y - 2, w - self.PAD, y + 2, fill=edge, width=0)
        self.create_rectangle(self.PAD + 1, y - 1, w - self.PAD - 1, y + 1, fill=SCREEN, width=0)
        if x > self.PAD:
            self.create_rectangle(self.PAD, y - 2, x, y + 2, fill=fill, width=0)
        self.create_image(round(x), y, image=self.knob)


class Scrollbar(tk.Canvas):
    """Vertical scrollbar with the tkinter protocol (set / command)."""

    def __init__(self, parent, command):
        super().__init__(parent, width=14, bg=SCREEN, bd=0, highlightthickness=0, takefocus=0)
        self.command, self.first, self.last, self.grab = command, 0.0, 1.0, None
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", lambda _e: setattr(self, "grab", None))

    def set(self, first, last):
        first, last = float(first), float(last)
        if (first, last) != (self.first, self.last):
            self.first, self.last = first, last
            self.redraw()

    def thumb(self):
        """top, bottom, free pixels, free part of the content"""
        span, room = max(1, self.winfo_height() - 40), 1 - (self.last - self.first)
        size = min(span, max(24, (1 - room) * span))
        top = 20 + (self.first / room * (span - size) if room > 1e-6 else 0)
        return top, top + size, span - size, room

    def press(self, e):
        top, bottom, _free, _room = self.thumb()
        if e.y < 20:
            self.command("scroll", -1, "units")
        elif e.y > self.winfo_height() - 20:
            self.command("scroll", 1, "units")
        elif top <= e.y <= bottom:
            self.grab = e.y - top
        else:
            self.command("scroll", -1 if e.y < top else 1, "pages")

    def drag(self, e):
        _top, _bottom, free, room = self.thumb()
        if self.grab is not None and free > 0:
            self.command("moveto", min(1.0, max(0.0, (e.y - self.grab - 20) / free)) * room)

    def redraw(self):
        self.delete("all")
        h = self.winfo_height()
        self.create_rectangle(0, 0, 1, h, fill=BAND, width=0)
        for y, up in ((2, True), (h - 16, False)):
            self.create_rectangle(3, y, 12, y + 14, fill=BAND, width=0)
            self.create_polygon(*((4, y + 9, 11, y + 9, 7.5, y + 4) if up else (4, y + 5, 11, y + 5, 7.5, y + 10)),
                                fill=MUTED)
        if self.last - self.first < .9999:
            top, bottom, _free, _room = self.thumb()
            self.create_rectangle(3, top, 12, bottom, fill="#525461", width=0)
            self.create_rectangle(3, top, 12, top + 2, fill=GOLD_EDGE, width=0)
            self.create_rectangle(3, bottom - 2, 12, bottom, fill="#8a4f10", width=0)


class _Tab(Control):
    def __init__(self, band, text, width, command):
        super().__init__(band, width, 39, bg=BAND)
        self.text, self.tab_w, self.active = text.upper(), width, False
        self.bind("<ButtonPress-1>", lambda _e: command())

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if self.active:
            fill, bar, line, fg = WHITE, GOLD, GOLD_EDGE if self.focused else WHITE, SCREEN
        elif self.hover or self.focused:
            fill, bar, line, fg = "#34353e", GOLD_TEXT if self.focused else "#9e782e", "#454652", WHITE
        else:
            fill, bar, line, fg = BAND, BAND, "#383944", LABEL
        self.create_rectangle(0, 0, w, h, fill=fill, width=0)
        self.create_rectangle(w - 1, 0, w, h, fill=line, width=0)
        self.create_rectangle(0, 0, w, 3, fill=bar, width=0)
        if self.active and self.focused:
            self.create_rectangle(0, h - 3, w, h, fill=GOLD_EDGE, width=0)
        spaced_text(self, w / 2, 21, self.text, font("ui", 13), fg, .8, anchor="center")


class Badge(tk.Canvas):
    """Small status badge in the header."""

    def __init__(self, parent):
        super().__init__(parent, height=28, width=10, bg=parent["bg"], bd=0, highlightthickness=0)
        self.shown = None

    def set(self, kind, text, max_width=470):
        if (kind, text) == self.shown:
            return
        self.shown = (kind, text)
        f = font("ui", 13)
        text = shorten(text, f, max_width)
        bg, edge, dot, fg = BADGES[kind]
        w = int(f.measure(text) + .4 * len(text)) + 43
        self.configure(width=w)
        self.delete("all")
        self.create_rectangle(0, 0, w - 1, 27, fill=bg, outline=edge)
        self.dot = smooth_dot(8, dot, bg)
        self.create_image(13, 10, image=self.dot, anchor="nw")
        spaced_text(self, 29, 14, text, f, fg, .4)


class Window:
    """Frame, header, tab band, pages and footer. Pages are tk.Frames of at least 982 x 590 pixels that grow with the
    window; when the screen is too low for that, the page scrolls instead."""
    PAGE_H = 590

    def __init__(self, root, name, version):
        self.root, self.pages, self.tabs, self.current, self.offset = root, [], [], None, 0
        root.configure(bg="#0b0b0d")
        root.minsize(1000, 420)
        root.geometry("1000x%d" % min(740, root.winfo_screenheight() - 90))
        root.iconphoto(True, art("icon"))
        self._dark_title_bar()
        foil_edges(root, WIN_FOIL, 8)
        rim = tk.Frame(root, bg="#0d0d10", bd=0)
        rim.place(x=8, y=8, relwidth=1, relheight=1, width=-16, height=-16)
        body = tk.Frame(rim, bg=SCREEN, bd=0)
        body.place(x=1, y=1, relwidth=1, relheight=1, width=-2, height=-2)

        head = box(body, HEADER, x=0, y=0, relwidth=1, height=56)
        box(head, GOLD_DARK, x=0, y=54, relwidth=1, height=2)
        accent = tk.PhotoImage(width=330, height=1)
        stops = ((0, "#fff2c2"), (.65, "#e8b53e"), (1, GOLD_DARK))
        accent.put("{%s}" % " ".join(_mix(stops, (i + .5) / 330) for i in range(330)))
        _images["accent"] = accent.zoom(1, 2)
        picture(head, "accent", x=0, y=54, width=330, height=2)
        picture(head, "gem", x=22, y=13, width=28, height=28)
        f = font("ui", 20)
        w = int(f.measure(name) + .6 * len(name)) + 2
        c = tk.Canvas(head, width=w, height=26, bg=HEADER, bd=0, highlightthickness=0)
        c.place(x=62, y=14)
        spaced_text(c, 0, 13, name, f, WHITE, .6)
        f = font("mono", 12, True)
        pill = box(head, "#2d261b", border="#8f6a28", x=62 + w + 11, y=16, height=22, width=f.measure(version) + 20)
        label(pill, version, f, GOLD_TEXT).place(relx=.5, rely=.5, anchor="center")
        self.head, self.notice_x = head, 62 + w + 11 + f.measure(version) + 20 + 14
        self.badge = Badge(head)
        self.badge.place(relx=1, x=-20, y=13, anchor="ne")

        band = self.band = box(body, BAND, x=0, y=56, relwidth=1, height=40)
        box(band, CARD, x=0, y=39, relwidth=1, height=1)
        box(band, GOLD_DARK, relx=1, x=-40, y=18, width=24, height=2)
        self.view = box(body, SCREEN, x=0, y=96, relwidth=1, relheight=1, height=-132)
        self.bar = Scrollbar(self.view, self._scroll)

        foot = box(body, STRIP, x=0, rely=1, y=-36, relwidth=1, height=36)
        box(foot, "#363740", x=0, y=0, relwidth=1, height=1)
        picture(foot, "diamond", x=18, y=14, width=8, height=8)
        self.footer = tk.StringVar(value="")
        label(foot, self.footer, font("text", 12), anchor="w").place(x=36, y=9, relwidth=1, width=-60, height=18)
        foil_corners(root, "win_", 20)
        self.view.bind("<Configure>", lambda _e: self._layout())
        root.bind_all("<MouseWheel>", self._wheel, add="+")

    def notice(self, text, command):
        """A gold button next to the version (a new version is ready)."""
        Button(self.head, text, command, "primary").place(x=self.notice_x, y=13, width=190, height=28)

    def _dark_title_bar(self):
        """Dark Windows title bar (Windows 10 2004 and newer; does nothing elsewhere)."""
        try:
            import ctypes
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            for attribute, value in ((20, 1), (35, 0x00272120)):       # dark mode; caption colour (Windows 11, BGR)
                v = ctypes.c_int(value)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attribute, ctypes.byref(v), 4)
        except Exception:
            pass

    def add(self, text, width):
        page = tk.Frame(self.view, bg=SCREEN, bd=0)
        tab = _Tab(self.band, text, width, lambda: self.select(page))
        tab.place(x=sum(t.tab_w for t in self.tabs), y=0, width=width, height=39)
        i = len(self.tabs)
        tab.bind("<Left>", lambda _e: self._step(i - 1))
        tab.bind("<Right>", lambda _e: self._step(i + 1))
        self.pages.append(page)
        self.tabs.append(tab)
        if self.current is None:
            self.select(page)
        return page

    def _step(self, i):
        i %= len(self.pages)
        self.select(self.pages[i])
        self.tabs[i].focus_set()

    def select(self, page):
        if page is self.current:
            return
        if self.current is not None:
            self.current.place_forget()
        self.current, self.offset = page, 0
        for p, t in zip(self.pages, self.tabs):
            t.flag("active", p is page)
        self._layout()

    def _layout(self):
        if self.current is None:
            return
        have = self.view.winfo_height()
        height = max(self.PAGE_H, have)
        self.offset = min(max(0, self.offset), height - have)
        self.current.place(x=0, y=-self.offset, relwidth=1, height=height)
        if have > 1 and height > have:
            self.bar.place(relx=1, x=-14, y=0, width=14, relheight=1)
            tk.Misc.lift(self.bar)
            self.bar.set(self.offset / height, (self.offset + have) / height)
        else:
            self.bar.place_forget()

    def _scroll(self, what, value, unit=None):
        have = self.view.winfo_height()
        if what == "moveto":
            self.offset = int(float(value) * max(self.PAGE_H, have))
        else:
            self.offset += int(value) * (40 if unit == "units" else max(40, have - 40))
        self._layout()

    def _wheel(self, event):
        if not isinstance(event.widget, tk.Text):
            self._scroll("scroll", -1 if event.delta > 0 else 1, "units")


class StatRow(tk.Canvas):
    """One live input of the card: name, big number, small text and a bar. Only moves what changed."""

    def __init__(self, parent, name, num_colour, bar_colour, centred=False):
        super().__init__(parent, height=62, bg=STAT, bd=0, highlightthickness=0)
        self.name, self.num_colour, self.bar_colour, self.centred = name.upper(), num_colour, bar_colour, centred
        self.frac, self.num, self.sub, self.w = 0.0, "", "", 0
        self.bind("<Configure>", lambda _e: self.build())

    def build(self):
        self.delete("all")
        w = self.w = self.winfo_width()
        spaced_text(self, 18, 22, self.name, font("ui", 13), LABEL, 1)
        self.create_rectangle(18, 37, w - 19, 52, fill=SCREEN, outline="#454652")
        for q in (.25, .75) if self.centred else (.25, .5, .75):
            x = round(19 + q * (w - 38))
            self.create_rectangle(x, 38, x + 1, 52, fill=ROW, width=0)
        self.fill = self.create_rectangle(0, 0, 0, 0, fill=self.bar_colour, width=0)
        if self.centred:
            self.create_rectangle(w // 2 - 1, 37, w // 2 + 1, 53, fill=LABEL, width=0)
        self.t_num = self.create_text(0, 19, anchor="e", font=font("mono", 20, True), fill=self.num_colour)
        self.t_sub = self.create_text(w - 18, 21, anchor="e", font=font("mono", 13), fill=LABEL)
        self.put_text()
        self.put_bar()

    def put_text(self):
        f = font("mono", 13)
        sub = shorten(self.sub, f, self.w - 300) if self.sub else ""
        self.itemconfigure(self.t_sub, text=sub)
        self.itemconfigure(self.t_num, text=self.num)
        self.coords(self.t_num, self.w - 18 - (f.measure(sub) + 14 if sub else 0), 19)

    def put_bar(self):
        x0, span = 19, self.w - 38
        if self.centred:
            mid = x0 + span / 2
            a, b = sorted((mid, mid + self.frac * span / 2))
        else:
            a, b = x0, x0 + self.frac * span
        self.coords(self.fill, round(a), 38, round(b), 52)
        self.itemconfigure(self.fill, state="normal" if round(b) > round(a) else "hidden")

    def set(self, frac, num, sub=""):
        if (num, sub) != (self.num, self.sub):
            self.num, self.sub = num, sub
            if self.w:
                self.put_text()
        if frac != self.frac:
            self.frac = frac
            if self.w:
                self.put_bar()


class Counters(tk.Canvas):
    """The lower block of the card: three counters and the buttons held right now."""

    def __init__(self, parent, names):
        super().__init__(parent, height=132, bg=STRIP, bd=0, highlightthickness=0)
        self.names, self.values, self.held = names, (0,) * len(names), ()
        self.bind("<Configure>", lambda _e: self.redraw())

    def set(self, values, held):
        if (values, held) != (self.values, self.held):
            self.values, self.held = values, held
            self.redraw()

    def redraw(self):
        self.delete("all")
        w = self.winfo_width()
        cell = (w - 36 - 12 * (len(self.names) - 1)) / len(self.names)
        for i, (name, value) in enumerate(zip(self.names, self.values)):
            x = round(18 + i * (cell + 12))
            self.create_rectangle(x, 12, round(x + cell), 70, fill=ROW, width=0)
            self.create_rectangle(x, 12, round(x + cell), 14, fill=GOLD_EDGE, width=0)
            spaced_text(self, x + 12, 29, name, font("ui", 12), LABEL, .4)
            self.create_text(x + 12, 51, text=str(value), anchor="w", font=font("mono", 24, True), fill=WHITE)
        self.create_rectangle(18, 82, w - 19, 117, fill=DEEP, outline="#363740")
        x = 31 + spaced_text(self, 31, 100, "HELD", font("ui", 12), MUTED, .8) + 8
        f = font("mono", 12, True)
        for text in self.held:
            text = "[%s]" % text
            pw = f.measure(text) + 18
            if x + pw > w - 28:
                self.create_text(x, 100, text="...", anchor="w", font=f, fill=GOLD_LIGHT)
                break
            self.create_rectangle(x, 89, x + pw, 110, fill="#352e20", outline="#c4902e")
            self.create_text(x + pw / 2, 100, text=text, font=f, fill=GOLD_LIGHT)
            x += pw + 8
