"""Always-on-top launcher for the Windows desktop."""

from collections.abc import Callable
import tkinter as tk

from .ui_theme import ACCENT, ALERT, FOCUS, PANEL


SIZE = 56
MARGIN = 18
TRANSPARENT = "#FF00FF"
DRAG_THRESHOLD = 5


class FloatingBall(tk.Toplevel):
    def __init__(self, root: tk.Tk, *, open_main: Callable[[], None], exit_app: Callable[[], None]):
        super().__init__(root, background=TRANSPARENT)
        self.title("InterviewMaster 悬浮球")
        self.overrideredirect(True)
        self.attributes("-topmost", True, "-toolwindow", True, "-transparentcolor", TRANSPARENT)
        left, top = _initial_position(root)
        self.geometry(f"{SIZE}x{SIZE}+{left}+{top}")
        self._open_main = open_main
        self._press_origin: tuple[int, int, int, int] | None = None
        self._dragging = False

        self.canvas = tk.Canvas(self, background=TRANSPARENT, highlightthickness=0, cursor="hand2")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_oval(3, 4, 53, 55, fill="#0A151C", outline="")
        self.rim = self.canvas.create_oval(2, 2, 53, 53, fill=PANEL, outline=FOCUS, width=2)
        for x, height in ((17, 8), (24, 18), (31, 25), (38, 13)):
            self.canvas.create_line(x, 27 - height / 2, x, 27 + height / 2,
                                    fill=ACCENT, width=4, capstyle="round")
        self.recording_dot = self.canvas.create_oval(42, 40, 51, 49, fill=ALERT, outline=PANEL, state="hidden")
        self.canvas.bind("<Enter>", lambda _event: self.canvas.itemconfigure(self.rim, outline=ACCENT))
        self.canvas.bind("<Leave>", lambda _event: self.canvas.itemconfigure(self.rim, outline=FOCUS))
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<ButtonRelease-3>", self._show_menu)

        self.menu = tk.Menu(self, tearoff=False)
        self.menu.add_command(label="打开 InterviewMaster", command=open_main)
        self.menu.add_separator()
        self.menu.add_command(label="退出 InterviewMaster", command=exit_app)

    def set_recording(self, recording: bool) -> None:
        self.canvas.itemconfigure(self.recording_dot, state="normal" if recording else "hidden")

    def _press(self, event: tk.Event) -> None:
        self._press_origin = event.x_root, event.y_root, self.winfo_rootx(), self.winfo_rooty()
        self._dragging = False

    def _move(self, event: tk.Event) -> None:
        if self._press_origin is None:
            return
        mouse_x, mouse_y, left, top = self._press_origin
        dx, dy = event.x_root - mouse_x, event.y_root - mouse_y
        if self._dragging or max(abs(dx), abs(dy)) >= DRAG_THRESHOLD:
            self._dragging = True
            # The explicit plus keeps these absolute coordinates on monitors left or above the primary one.
            self.geometry(f"+{left + dx}+{top + dy}")

    def _release(self, _event: tk.Event) -> None:
        if self._press_origin is None:
            return
        self._press_origin = None
        if not self._dragging:
            self._open_main()

    def _show_menu(self, event: tk.Event) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()


def _initial_position(root: tk.Tk) -> tuple[int, int]:
    from ctypes import WinDLL, byref, c_void_p, wintypes

    area = wintypes.RECT()
    get_work_area = WinDLL("user32").SystemParametersInfoW
    get_work_area.argtypes = (wintypes.UINT, wintypes.UINT, c_void_p, wintypes.UINT)
    get_work_area.restype = wintypes.BOOL
    spi_get_work_area = 0x0030
    if get_work_area(spi_get_work_area, 0, byref(area), 0):
        return area.right - SIZE - MARGIN, area.top + MARGIN
    return root.winfo_screenwidth() - SIZE - MARGIN, MARGIN
