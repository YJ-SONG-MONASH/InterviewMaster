"""Colors, typography, and native widget styles for the interview workspace."""

from math import ceil, sqrt
import sys
import tkinter as tk
from tkinter import ttk

BACKGROUND = "#0D1420"
PANEL = "#141F2E"
FIELD = "#0F1826"
BORDER = "#2B3B50"
TEXT = "#E8EFFA"
MUTED = "#A6B5CA"
DIM = "#889CB4"
ACCENT = "#83E4C4"
ON_ACCENT = "#142B28"
FOCUS = "#63BDAA"
ALERT = "#FFAB9D"
SELECTION = "#294558"

FONT = ("Microsoft YaHei UI", 10)
SMALL_FONT = ("Microsoft YaHei UI", 9)
TRANSCRIPT_FONT = ("Microsoft YaHei UI", 11)
ANSWER_FONT = ("Microsoft YaHei UI", 12)


def create_text_area(parent: tk.Misc, *, font: tuple = TRANSCRIPT_FONT, editable: bool = False) -> tk.Text:
    body = tk.Frame(parent, background=FIELD, highlightthickness=1, highlightbackground=BORDER)
    body.grid(row=2, column=0, sticky="nsew", padx=14, pady=(0, 13))
    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)
    widget = tk.Text(body, state="normal" if editable else "disabled", wrap="char",
                     width=1, height=1, font=font, undo=editable, insertbackground=TEXT,
                     background=FIELD, foreground=TEXT, padx=13, pady=8, spacing1=1, spacing3=6,
                     relief="flat", borderwidth=0, highlightthickness=0, selectbackground=SELECTION)
    scrollbar = ttk.Scrollbar(body, orient="vertical", command=widget.yview, style="Reading.Vertical.TScrollbar")

    def update_scrollbar(first: str, last: str) -> None:
        scrollbar.set(first, last)
        fits = float(first) == 0 and float(last) == 1
        scrollbar.state(("disabled",) if fits else ("!disabled",))

    widget.configure(yscrollcommand=update_scrollbar)
    widget.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns")
    return widget


def configure_styles(root: tk.Tk) -> tuple[tk.PhotoImage, tk.PhotoImage]:
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BACKGROUND, foreground=TEXT, font=FONT)
    style.configure("Title.TLabel", font=("Segoe UI Semibold", 23), foreground=TEXT)
    style.configure("Muted.TLabel", foreground=MUTED, font=SMALL_FONT)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("Panel.TLabel", background=PANEL, foreground=MUTED, font=SMALL_FONT)
    style.configure("PanelActive.TLabel", background=PANEL, foreground=ACCENT, font=SMALL_FONT)
    style.configure("PanelAlert.TLabel", background=PANEL, foreground=ALERT, font=SMALL_FONT)
    style.configure("Section.TLabel", background=PANEL, foreground=TEXT,
                    font=("Microsoft YaHei UI", 12, "bold"))
    style.configure("Control.TLabel", background=PANEL, foreground=TEXT)
    for name, fill, color in (
        ("Pending", "#1A2839", MUTED),
        ("Connected", "#17332F", ACCENT),
        ("Disconnected", "#39262F", ALERT),
    ):
        style.configure(f"{name}.TLabel", background=fill, foreground=color, font=SMALL_FONT, padding=(11, 6))

    for name, fill, hover, edge, color, padding in (
        ("TButton", "#1A2839", "#24374B", BORDER, TEXT, (12, 6)),
        ("Quiet.TButton", "#1A2839", "#26394D", "#34465C", MUTED, (9, 4)),
        ("Compact.TButton", "#1A2839", "#26394D", "#34465C", MUTED, (7, 2)),
        ("Ghost.TButton", BACKGROUND, "#1A2839", BACKGROUND, MUTED, (8, 4)),
        ("Capture.TButton", "#1C3838", "#254A47", "#365F58", ACCENT, (13, 6)),
        ("Recording.TButton", "#3B2C35", "#4B3540", "#6B434B", ALERT, (13, 6)),
        ("Primary.TButton", ACCENT, "#A8ECD7", ACCENT, ON_ACCENT, (16, 7)),
    ):
        style.configure(
            name, background=fill, foreground=color, bordercolor=edge, lightcolor=edge, darkcolor=edge,
            focuscolor=FOCUS, borderwidth=1, padding=padding, width=0,
        )
        style.map(
            name, background=[("disabled", "#182434"), ("active", hover)],
            foreground=[("disabled", "#8394AA")],
            bordercolor=[("disabled", "#26354A"), ("focus", FOCUS), ("active", edge)],
            lightcolor=[("disabled", "#26354A"), ("focus", FOCUS), ("active", edge)],
            darkcolor=[("disabled", "#26354A"), ("focus", FOCUS), ("active", edge)],
        )
    style.configure("Compact.TButton", font=SMALL_FONT)

    field_colors = {
        "background": FIELD, "fieldbackground": FIELD, "foreground": TEXT, "insertcolor": TEXT,
        "bordercolor": BORDER, "lightcolor": FIELD, "darkcolor": FIELD,
        "selectbackground": SELECTION, "selectforeground": TEXT,
    }
    style.configure("TEntry", **field_colors, padding=(10, 7))
    style.configure("TCombobox", **field_colors, arrowcolor=MUTED, arrowsize=12, padding=(9, 5))
    style.configure("Compact.TCombobox", padding=(6, 2), font=SMALL_FONT)
    for name in ("TEntry", "TCombobox"):
        style.map(
            name, fieldbackground=[("disabled", "#182434"), ("!disabled", FIELD)],
            foreground=[("disabled", DIM), ("!disabled", TEXT)],
            bordercolor=[("focus", FOCUS), ("!focus", BORDER)],
            lightcolor=[("focus", FIELD), ("!focus", FIELD)],
            darkcolor=[("focus", FIELD), ("!focus", FIELD)],
        )
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", SELECTION)
    root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
    root.option_add("*TCombobox*Listbox.font", FONT)

    switches = (_switch_icon(root, False), _switch_icon(root, True))
    style.element_create("PanelSwitch.indicator", "image", switches[0], ("selected", switches[1]))
    style.layout("Panel.TCheckbutton", [
        ("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("PanelSwitch.indicator", {"side": "left"}),
            ("Checkbutton.focus", {"side": "left", "children": [
                ("Checkbutton.label", {"sticky": "w"}),
            ]}),
        ]}),
    ])
    style.configure("Panel.TCheckbutton", background=PANEL, foreground=MUTED, focuscolor=FOCUS, padding=(4, 4))
    style.map(
        "Panel.TCheckbutton", background=[("active", PANEL)],
        foreground=[("selected", ACCENT), ("active", TEXT)],
    )

    style.layout("Reading.Vertical.TScrollbar", [
        ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"sticky": "nswe"}),
        ]}),
    ])
    style.configure("Reading.Vertical.TScrollbar", background="#3A5068", troughcolor=FIELD,
                    bordercolor=FIELD, lightcolor="#3A5068", darkcolor="#3A5068",
                    arrowsize=8, gripcount=0, borderwidth=0)
    style.map("Reading.Vertical.TScrollbar", background=[
        ("disabled", FIELD), ("pressed", "#627D97"), ("active", "#58718B"),
    ], lightcolor=[("disabled", FIELD)], darkcolor=[("disabled", FIELD)])
    return switches


def _switch_icon(root: tk.Tk, enabled: bool) -> tk.PhotoImage:
    icon = tk.PhotoImage(master=root, width=35, height=17)
    track = "#34665D" if enabled else "#35465E"
    knob = ACCENT if enabled else MUTED
    for y in range(17):
        inset = ceil(8 - sqrt(72.25 - (y - 8) ** 2))
        icon.put(track, to=(inset, y, 30 - inset, y + 1))
    center = 21 if enabled else 8
    for y in range(3, 14):
        radius = int(sqrt(30.25 - (y - 8) ** 2))
        icon.put(knob, to=(center - radius, y, center + radius + 1, y + 1))
    return icon


def create_app_icon(root: tk.Tk) -> tk.PhotoImage:
    icon = tk.PhotoImage(master=root, width=34, height=34)
    icon.put("#20403C", to=(3, 1, 31, 33))
    icon.put("#20403C", to=(1, 3, 33, 31))
    for x, length in ((8, 8), (13, 17), (18, 23), (23, 13)):
        top = (34 - length) // 2
        icon.put(ACCENT, to=(x, top, x + 3, top + length))
    root.iconphoto(True, icon)
    if sys.platform == "win32":
        root.after_idle(_style_windows_caption, root)
    return icon


def _style_windows_caption(root: tk.Tk) -> None:
    from ctypes import WinDLL, byref, c_void_p, sizeof, wintypes

    user = WinDLL("user32")
    get_ancestor = user.GetAncestor
    get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    get_ancestor.restype = wintypes.HWND
    window = get_ancestor(root.winfo_id(), 2)
    if not window:
        return
    set_attribute = WinDLL("dwmapi").DwmSetWindowAttribute
    set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, c_void_p, wintypes.DWORD]
    set_attribute.restype = wintypes.LONG
    dark_mode = wintypes.BOOL(True)
    set_attribute(window, 20, byref(dark_mode), sizeof(dark_mode))
    for attribute, color in ((35, BACKGROUND), (36, MUTED)):
        rgb = bytes.fromhex(color[1:])
        value = wintypes.DWORD(int.from_bytes(rgb, "little"))
        set_attribute(window, attribute, byref(value), sizeof(value))
