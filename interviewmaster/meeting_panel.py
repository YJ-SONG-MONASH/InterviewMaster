"""Inline meeting background, material selection, and summary controls."""

from collections.abc import Callable
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from .models import KNOWLEDGE_DIR
from .ui_theme import ANSWER_FONT, BORDER, FONT, PANEL, create_text_area


class MeetingInputs(tk.Frame):
    def __init__(self, parent: tk.Misc):
        super().__init__(parent, background=PANEL, highlightthickness=1, highlightbackground=BORDER)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.materials: tuple[Path, ...] = ()
        ttk.Label(self, text="会议背景", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=13, pady=(5, 3),
        )
        self.background_view = create_text_area(self, font=FONT, editable=True)
        self.background_view.configure(height=2, pady=4, spacing1=0, spacing3=2)
        self.background_view.master.grid_configure(pady=(0, 7))

        materials = ttk.Frame(self, style="Panel.TFrame")
        materials.grid(row=0, column=0, sticky="e", padx=12, pady=(4, 3))
        self.material_choices = ttk.Combobox(materials, width=10, state="disabled", style="Compact.TCombobox")
        self.material_choices.set("未选择资料")
        self.material_choices.pack(side="left")
        ttk.Button(materials, text="选择资料", command=self._choose_materials, style="Compact.TButton").pack(
            side="left", padx=(5, 0),
        )
        self.clear_materials_button = ttk.Button(
            materials, text="移除", command=self._clear_materials, style="Compact.TButton", state="disabled",
        )
        self.clear_materials_button.pack(side="left", padx=(5, 0))

    def _choose_materials(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self, title="选择本次会议资料", initialdir=str(KNOWLEDGE_DIR),
            filetypes=[("会议资料", ("*.txt", "*.md", "*.pdf", "*.docx"))],
        )
        if paths:
            self.materials = tuple(Path(path) for path in paths)
            self.material_choices.configure(values=tuple(path.name for path in self.materials), state="readonly")
            self.material_choices.current(0)
            self.clear_materials_button.state(("!disabled",))

    def _clear_materials(self) -> None:
        self.materials = ()
        self.material_choices.configure(values=(), state="disabled")
        self.material_choices.set("未选择资料")
        self.clear_materials_button.state(("disabled",))

    def clear(self) -> None:
        self.background_view.delete("1.0", "end")
        self.background_view.edit_reset()
        self._clear_materials()


class MeetingSummaryPanel(tk.Frame):
    def __init__(self, parent: tk.Misc, *, generate: Callable[[], None], cancel: Callable[[], None],
                 context_changed: Callable[[], None], auto_changed: Callable[[], None]):
        super().__init__(parent, background=PANEL, highlightthickness=1, highlightbackground=BORDER)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.use_context = tk.BooleanVar(self, value=False)
        self.auto_update = tk.BooleanVar(self, value=True)
        self.status = tk.StringVar(self, value="开始采音后，每分钟检查新转写")

        ttk.Label(self, text="会议总结", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=13, pady=(6, 4),
        )
        actions = ttk.Frame(self, style="Panel.TFrame")
        actions.grid(row=0, column=0, sticky="e", padx=12, pady=(5, 4))
        self.generate_button = ttk.Button(actions, text="立即总结", command=generate, style="Compact.TButton")
        self.generate_button.pack(side="left", padx=(0, 5))
        self.cancel_button = ttk.Button(actions, text="取消", command=cancel, style="Compact.TButton")
        self.cancel_button.pack(side="left")

        label = ttk.Label(self, textvariable=self.status, style="Panel.TLabel")
        label.grid(row=1, column=0, sticky="w", padx=13, pady=(0, 5))
        self.bind("<Configure>", lambda event: label.configure(wraplength=max(135, event.width - 26)))
        self.summary_view = create_text_area(self, font=ANSWER_FONT)
        self.summary_view.master.grid_configure(pady=(0, 5))

        options = ttk.Frame(self, style="Panel.TFrame")
        options.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 5))
        self.auto_button = ttk.Checkbutton(options, text="每分钟", variable=self.auto_update,
                                           command=auto_changed, style="Panel.TCheckbutton")
        self.auto_button.pack(side="left")
        self.context_button = ttk.Checkbutton(options, text="用于提问", variable=self.use_context,
                                              command=context_changed, style="Panel.TCheckbutton")
        self.context_button.pack(side="left", padx=(2, 0))
        self.copy_button = ttk.Button(options, text="复制", command=self._copy_summary, style="Compact.TButton")
        self.copy_button.pack(side="right")

    def _copy_summary(self) -> None:
        text = self.summary_view.get("1.0", "end-1c")
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            self.status.set("复制失败")
        else:
            self.status.set("已复制会议纪要")

    def update_controls(self, *, busy: bool, can_cancel: bool, has_summary: bool) -> None:
        self.generate_button.state(("disabled",) if busy else ("!disabled",))
        self.cancel_button.state(("!disabled",) if can_cancel else ("disabled",))
        self.context_button.state(("!disabled",) if has_summary else ("disabled",))
        self.copy_button.state(("!disabled",) if has_summary and not busy else ("disabled",))

    def reset_status(self) -> None:
        self.status.set("开始采音后，每分钟检查新转写" if self.auto_update.get()
                        else "自动总结已关闭，可以立即总结")
