"""Native desktop interface and session controls."""

from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
from queue import Empty, Queue, SimpleQueue
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .answer_settings import ANSWER_SETTINGS_PATH, MAX_REQUIREMENTS_LENGTH, AnswerSettings
from .audio import AudioCapture, AudioDevice, SpeechRecognizer, list_audio_devices
from .codex_server import AnswerCancelled, AnswerSpeed, AppServerError, CodexAppServer, CodexModel
from .context import (
    NO_INTERVIEW_QUESTION, RECENT_ANSWER_LIMIT, Evidence, KnowledgeBase, TranscriptLine, build_prompt,
    load_knowledge, looks_like_question,
)
from .floating_ball import FloatingBall
from .models import KNOWLEDGE_DIR
from .ui_theme import (
    ANSWER_FONT, BACKGROUND, BORDER, DIM, FIELD, FONT, MUTED, PANEL, SELECTION, TEXT, TRANSCRIPT_FONT,
    configure_styles, create_app_icon,
)

DEFAULT_MODEL = "Codex 默认"
PREFERRED_MODEL = "gpt-6.2-sol"
FOLLOW_CODEX = "跟随 Codex"
STANDARD_SPEED = "标准"
FAST_SPEED = "Fast"
ULTRAFAST_SPEED = "Ultrafast"
SPEED_OPTIONS: dict[str, AnswerSpeed | None] = {
    FOLLOW_CODEX: None, STANDARD_SPEED: "standard", FAST_SPEED: "fast", ULTRAFAST_SPEED: "ultrafast",
}
SPEED_LABELS = {speed: name for name, speed in SPEED_OPTIONS.items() if speed is not None}


@dataclass
class AnswerRequest:
    question: str
    prompt: str
    excerpts: list[Evidence]
    automatic: bool
    explicit_question: bool
    model: str
    speed: AnswerSpeed | None
    started_at: float = field(default_factory=monotonic)
    cancel: Event = field(default_factory=Event)
    first_text: float | None = None
    retain_in_context: bool = True


class InterviewMaster:
    def __init__(self, root: tk.Tk, *, with_floating_ball: bool = False,
                 answer_settings_path: Path = ANSWER_SETTINGS_PATH):
        self.root = root
        self.answer_settings_path = answer_settings_path
        self.answer_settings = AnswerSettings.load(answer_settings_path)
        self.floating_ball: FloatingBall | None = None
        self._restore_zoomed = False
        self.events = SimpleQueue()
        self.jobs = Queue()
        self.closing = Event()
        self.devices: list[AudioDevice] = []
        self.capture: AudioCapture | None = None
        self.capture_id = 0
        self.listening = False
        self.finishing_capture = False
        self.resume_capture_after_clear = False
        self.recognizer = SpeechRecognizer()
        self.knowledge = KnowledgeBase([])
        self.transcript: list[TranscriptLine] = []
        self.answers: list[tuple[str, str, list[Evidence]]] = []
        self.recent_answers: deque[tuple[str, str]] = deque(maxlen=RECENT_ANSWER_LIMIT)
        self.excerpts: list[Evidence] = []
        self.active_answer: AnswerRequest | None = None
        self.last_automatic = 0.0
        self.last_question = ""
        self.last_automatic_ignored = False
        self.connecting = False
        self.connected = False
        self.prepare_timer: str | None = None
        self.refreshing_devices = False
        self.model_catalog: dict[str, CodexModel] = {}
        self.default_model: str | None = None

        self.audio_status = tk.StringVar(value="等待采音")
        self.codex_status = tk.StringVar(value="Codex · 正在连接")
        self.answer_status = tk.StringVar(value="输入问题，或从可见转写生成回答")
        self.context_status = tk.StringVar()
        self._update_context_status()
        self.knowledge_status = tk.StringVar(value="正在载入资料")
        self.model_name = tk.StringVar(value=os.environ.get("INTERVIEWMASTER_MODEL", "").strip() or DEFAULT_MODEL)
        self.speed_name = tk.StringVar(value=FOLLOW_CODEX)
        self.model_hint = tk.StringVar(value="可直接输入模型 ID")
        self.automatic = tk.BooleanVar(value=False)
        self.on_top = tk.BooleanVar(value=False)
        self._build_window(with_floating_ball)
        if with_floating_ball:
            self.floating_ball = FloatingBall(root, open_main=self._show_main_window, exit_app=self.close)

        self.worker = Thread(target=self._model_loop, name="InterviewMaster Codex", daemon=True)
        self.worker.start()
        self._connect()
        self._refresh_devices()
        self._index_knowledge()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(45, self._poll)

    def _build_window(self, with_floating_ball: bool) -> None:
        root = self.root
        root.title("InterviewMaster")
        root.geometry("1120x735")
        root.minsize(850, 620)
        root.configure(background=BACKGROUND)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)
        self.switch_icons = configure_styles(root)
        self.app_icon = create_app_icon(root)

        header = ttk.Frame(root)
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(16, 14))
        ttk.Label(header, image=self.app_icon).pack(side="left", padx=(0, 10))
        ttk.Label(header, text="InterviewMaster", style="Title.TLabel").pack(side="left")
        if with_floating_ball:
            self.collapse_button = ttk.Button(header, text="收起到悬浮球", command=self._hide_main_window,
                                              style="Quiet.TButton")
            self.collapse_button.pack(side="right", padx=(8, 0))
        self.connect_button = ttk.Button(header, text="连接 Codex", command=self._connect, style="Quiet.TButton")
        self.connect_button.pack(side="right")
        self.connection_label = ttk.Label(header, textvariable=self.codex_status, style="Pending.TLabel")
        self.connection_label.pack(side="right", padx=(12, 8))

        settings = self._surface(root)
        settings.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 13))
        settings.columnconfigure(0, weight=1)
        generation = ttk.Frame(settings, style="Panel.TFrame")
        generation.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 7))
        generation.columnconfigure(4, weight=1)
        ttk.Label(generation, text="模型", style="Control.TLabel", width=9).grid(row=0, column=0, sticky="w")
        self.model_choice = ttk.Combobox(generation, textvariable=self.model_name,
                                         values=(DEFAULT_MODEL,), width=27)
        self.model_choice.grid(row=0, column=1, sticky="w")
        ttk.Label(generation, text="速度", style="Control.TLabel").grid(row=0, column=2, padx=(17, 8))
        self.speed_choice = ttk.Combobox(generation, textvariable=self.speed_name, state="readonly", width=12)
        self.speed_choice.grid(row=0, column=3, sticky="w")
        ttk.Label(generation, textvariable=self.model_hint, style="Panel.TLabel", wraplength=250).grid(
            row=0, column=4, sticky="w", padx=(12, 0),
        )
        self.model_name.trace_add("write", self._update_model_options)
        self.speed_name.trace_add("write", self._update_model_options)
        self._update_model_options()

        tk.Frame(settings, background=BORDER, height=1).grid(row=1, column=0, padx=14, sticky="ew")
        toolbar = ttk.Frame(settings, style="Panel.TFrame")
        toolbar.grid(row=2, column=0, sticky="ew", padx=14, pady=(7, 8))
        toolbar.columnconfigure(1, weight=1)
        ttk.Label(toolbar, text="音频来源", style="Control.TLabel", width=9).grid(row=0, column=0, sticky="w")
        self.device_choice = ttk.Combobox(toolbar, state="readonly", width=18)
        self.device_choice.grid(row=0, column=1, sticky="ew")
        self.device_refresh = ttk.Button(toolbar, text="刷新", command=self._refresh_devices, style="Quiet.TButton")
        self.device_refresh.grid(row=0, column=2, padx=(7, 9))
        self.capture_button = ttk.Button(toolbar, text="开始采音", style="Capture.TButton",
                                         command=self.toggle_capture)
        self.capture_button.grid(row=0, column=3)
        ttk.Checkbutton(toolbar, text="自动提问", variable=self.automatic, style="Panel.TCheckbutton").grid(
            row=0, column=4, padx=(9, 5))
        ttk.Checkbutton(toolbar, text="置顶", variable=self.on_top, style="Panel.TCheckbutton",
                        command=lambda: root.attributes("-topmost", self.on_top.get())).grid(row=0, column=5)

        board = ttk.Frame(root)
        board.grid(row=2, column=0, padx=24, sticky="nsew")
        board.columnconfigure(0, weight=10, uniform="board")
        board.columnconfigure(1, weight=11, uniform="board")
        board.rowconfigure(0, weight=1)

        transcript_panel = self._panel(board, 0, "实时转写")
        self.clear_button = ttk.Button(transcript_panel, text="清屏", command=self.clear_screen, style="Quiet.TButton")
        self.clear_button.grid(row=0, column=0, sticky="e", padx=14, pady=(10, 5))
        self.capture_label = ttk.Label(transcript_panel, textvariable=self.audio_status, style="Panel.TLabel")
        self.capture_label.grid(row=1, column=0, sticky="w", padx=15, pady=(0, 10))
        transcript_panel.bind("<Configure>", lambda event: self.capture_label.configure(
            wraplength=max(170, event.width - 32)))
        self.transcript_view = self._text_area(transcript_panel, font=TRANSCRIPT_FONT)
        self.transcript_view.tag_configure("time", foreground=DIM)
        self.transcript_view.tag_configure("partial", foreground=MUTED)
        self.transcript_view.mark_set("partial_start", "1.0")
        self.transcript_view.mark_gravity("partial_start", "left")

        answer_panel = self._panel(board, 1, "回答建议")
        answer_actions = ttk.Frame(answer_panel, style="Panel.TFrame")
        answer_actions.grid(row=0, column=0, sticky="e", padx=14, pady=(10, 5))
        self.answer_settings_button = ttk.Button(answer_actions, text="回答设置", command=self._edit_answer_settings,
                                                 style="Quiet.TButton")
        self.answer_settings_button.pack(side="left", padx=(0, 6))
        self.cancel_button = ttk.Button(answer_actions, text="取消", command=self.cancel_answer, style="Quiet.TButton")
        self.cancel_button.pack(side="left")
        answer_label = ttk.Label(answer_panel, textvariable=self.answer_status, style="Panel.TLabel")
        answer_label.grid(row=1, column=0, sticky="w", padx=15, pady=(0, 10))
        answer_panel.bind("<Configure>", lambda event: answer_label.configure(
            wraplength=max(170, event.width - 32)))
        self.answer_view = self._text_area(answer_panel, font=ANSWER_FONT)
        self.reference_area = ttk.Frame(answer_panel, style="Panel.TFrame")
        self.reference_area.grid(row=3, column=0, padx=14, pady=(0, 12), sticky="ew")
        self.reference_area.grid_remove()
        self.reference_area.columnconfigure(1, weight=1)
        ttk.Label(self.reference_area, text="本地相关资料", style="Panel.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 10),
        )
        self.evidence = ttk.Combobox(self.reference_area, state="readonly", width=15)
        self.evidence.grid(row=0, column=1, sticky="ew")
        self.evidence_button = ttk.Button(self.reference_area, text="查看片段", command=self._view_excerpt,
                                          style="Quiet.TButton")
        self.evidence_button.grid(row=0, column=2, sticky="e", padx=(7, 0))
        self.evidence.bind("<Return>", lambda _event: self._view_excerpt())

        question_bar = self._surface(root)
        question_bar.grid(row=3, column=0, sticky="ew", padx=24, pady=(12, 5))
        question_bar.columnconfigure(1, weight=1)
        ttk.Label(question_bar, text="手动提问", style="Control.TLabel").grid(row=0, column=0, padx=(14, 10))
        self.question = ttk.Entry(question_bar, font=TRANSCRIPT_FONT)
        self.question.grid(row=0, column=1, sticky="ew", pady=9)
        self.question.bind("<Return>", self._submit_question)
        self.ask_button = ttk.Button(question_bar, text="生成回答", style="Primary.TButton",
                                     command=self._submit_question)
        self.ask_button.grid(row=0, column=2, padx=(8, 6))
        self.ask_latest_button = ttk.Button(question_bar, text="根据转写回答 F9",
                                            command=self._ask, style="Quiet.TButton")
        self.ask_latest_button.grid(row=0, column=3, padx=(0, 12))

        tools = ttk.Frame(root)
        tools.grid(row=4, column=0, sticky="ew", padx=24, pady=(0, 6))
        self.index_button = ttk.Button(tools, text="重建索引", command=self._index_knowledge, style="Ghost.TButton")
        ttk.Button(tools, text="打开资料目录", command=self._open_knowledge, style="Ghost.TButton").pack(side="left")
        self.index_button.pack(side="left", padx=(1, 6))
        ttk.Label(tools, textvariable=self.knowledge_status, style="Muted.TLabel").pack(side="left")
        ttk.Button(tools, text="导出复盘", command=self._export, style="Quiet.TButton").pack(side="right")
        ttk.Label(root, textvariable=self.context_status,
                  style="Muted.TLabel").grid(row=5, column=0, sticky="w", padx=26, pady=(0, 13))
        self.codex_status.trace_add("write", self._refresh_status_colors)
        self.audio_status.trace_add("write", self._refresh_status_colors)
        self._refresh_status_colors()
        root.bind("<F8>", lambda _event: self.toggle_capture())
        root.bind("<F9>", lambda _event: self._ask())
        root.bind("<Escape>", lambda _event: self.cancel_answer())
        self._update_controls()
        self.question.focus_set()

    @staticmethod
    def _surface(parent: tk.Misc) -> tk.Frame:
        return tk.Frame(parent, background=PANEL, highlightthickness=1, highlightbackground=BORDER)

    @staticmethod
    def _panel(parent: ttk.Frame, column: int, title: str) -> tk.Frame:
        panel = InterviewMaster._surface(parent)
        panel.grid(row=0, column=column, sticky="nsew", padx=(0, 6) if column == 0 else (6, 0))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)
        ttk.Label(panel, text=title, style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=15, pady=(12, 6),
        )
        return panel

    def _refresh_status_colors(self, *_trace_args) -> None:
        codex = self.codex_status.get()
        if "失败" in codex:
            connection_style = "Disconnected.TLabel"
        elif "正在" in codex:
            connection_style = "Pending.TLabel"
        else:
            connection_style = "Connected.TLabel"
        self.connection_label.configure(style=connection_style)
        audio = self.audio_status.get()
        recording = audio.startswith("采音中")
        if recording:
            capture_style = "PanelActive.TLabel"
        elif audio.startswith(("采音出错", "未找到")):
            capture_style = "PanelAlert.TLabel"
        else:
            capture_style = "Panel.TLabel"
        self.capture_label.configure(style=capture_style)
        if self.floating_ball is not None:
            self.floating_ball.set_recording(recording)

    @staticmethod
    def _text_area(parent: tk.Misc, *, font: tuple = TRANSCRIPT_FONT, editable: bool = False) -> tk.Text:
        body = tk.Frame(parent, background=FIELD, highlightthickness=1, highlightbackground=BORDER)
        body.grid(row=2, column=0, sticky="nsew", padx=14, pady=(0, 13))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        widget = tk.Text(body, state="normal" if editable else "disabled", wrap="char",
                         width=1, height=1, font=font, undo=editable, insertbackground=TEXT,
                         background=FIELD, foreground=TEXT, padx=13, pady=11, spacing1=1, spacing3=6,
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

    def _update_controls(self) -> None:
        available = self.capture is None and bool(self.devices) and not self.refreshing_devices
        self.capture_button.configure(text="停止采音" if self.listening else "开始采音",
                                      style="Recording.TButton" if self.listening else "Capture.TButton",
                                      state="normal" if available or self.listening else "disabled")
        updating_audio = self.capture is not None or self.refreshing_devices
        self.device_choice.configure(state="disabled" if updating_audio else "readonly")
        self.device_refresh.configure(state="disabled" if updating_audio else "normal")
        self.connect_button.configure(state="disabled" if self.connecting or self.active_answer else "normal")
        busy = self.active_answer is not None
        self.ask_button.configure(state="disabled" if busy else "normal")
        self.ask_latest_button.configure(state="disabled" if busy else "normal")
        self.cancel_button.configure(state="normal" if busy and not self.active_answer.cancel.is_set()
                                     else "disabled")
        self.evidence_button.configure(state="normal" if self.excerpts else "disabled")

    def _refresh_devices(self) -> None:
        if self.capture is not None or self.refreshing_devices:
            return
        self.refreshing_devices = True
        self._update_controls()

        def refresh():
            try:
                self.events.put(("devices", list_audio_devices(), ""))
            except Exception as error:
                self.events.put(("devices", [], str(error)))

        Thread(target=refresh, name="InterviewMaster devices", daemon=True).start()

    def toggle_capture(self) -> None:
        if self.closing.is_set():
            return
        if self.listening:
            self.listening = False
            self.finishing_capture = True
            self.capture.stop(finalize=True)
            self.audio_status.set("正在停止采音")
            if self.active_answer is not None and self.active_answer.automatic:
                self.cancel_answer()
            self._update_controls()
            return

        selected = self.device_choice.current()
        if self.capture is not None or self.refreshing_devices or not 0 <= selected < len(self.devices):
            return
        self.capture_id += 1
        capture_id = self.capture_id
        self.capture = AudioCapture(
            self.devices[selected], self.recognizer,
            lambda kind, content: self.events.put(("capture", capture_id, kind, content)),
        )
        self.listening = True
        self.last_automatic = 0.0
        self.last_question = ""
        self.last_automatic_ignored = False
        self.audio_status.set("正在启动本地转写")
        self.capture.start()
        self._update_controls()

    def _capture_event(self, capture_id: int, kind: str, content: str) -> None:
        if capture_id != self.capture_id:
            return
        if kind == "stopped":
            self.capture = None
            self.listening = False
            if self.finishing_capture:
                self.finishing_capture = False
                self._show_transcript()
            if self.resume_capture_after_clear:
                self.resume_capture_after_clear = False
                self.toggle_capture()
            else:
                if self.audio_status.get() == "正在停止采音":
                    self.audio_status.set("采音已停止")
                self._update_controls()
        elif kind == "final" and (self.listening or self.finishing_capture):
            line = TranscriptLine(self.capture.device.kind, content, datetime.now().strftime("%H:%M:%S"))
            self.transcript.append(line)
            following_live = self._show_transcript(line)
            if not self.listening:
                return
            normalized = "".join(content.casefold().split()).strip("。？！,.?!")
            elapsed = monotonic() - self.last_automatic
            repeat = normalized == self.last_question and elapsed < 25
            if (following_live and self.automatic.get() and self.active_answer is None
                    and looks_like_question(content, allow_follow_up=bool(self.recent_answers))
                    and (elapsed >= 8 or self.last_automatic_ignored) and not repeat):
                if self._ask(automatic=True):
                    self.last_automatic = monotonic()
                    self.last_question = normalized
                    self.last_automatic_ignored = False
        elif self.listening:
            if kind == "started":
                self.audio_status.set(f"采音中 · {content}")
            elif kind == "error":
                self.audio_status.set(f"采音出错 · {content}")
                self.listening = False
                self._show_transcript()
                self._update_controls()
            elif kind == "partial":
                self._show_transcript(partial=content)

    def _show_transcript(self, line: TranscriptLine | None = None, partial: str = "") -> bool:
        viewer = self.transcript_view
        follow = viewer.yview()[1] == 1.0
        viewer.configure(state="normal")
        viewer.delete("partial_start", "end-1c")
        if line is not None:
            viewer.insert("end-1c", f"{line.clock}  {line.source}  ", "time")
            viewer.insert("end-1c", line.text + "\n")
            viewer.mark_set("partial_start", "end-1c")
        if partial:
            viewer.insert("end-1c", partial, "partial")
        viewer.configure(state="disabled")
        if follow:
            viewer.see("end")
        return follow

    def _visible_transcript(self) -> str:
        viewer = self.transcript_view
        viewer.update_idletasks()
        if not viewer.winfo_viewable() or self.root.state() in {"iconic", "withdrawn"}:
            return ""

        border = sum(viewer.winfo_pixels(str(viewer.cget(option))) for option in ("borderwidth", "highlightthickness"))
        left = border + viewer.winfo_pixels(str(viewer.cget("padx")))
        top = border + viewer.winfo_pixels(str(viewer.cget("pady")))
        bottom = viewer.winfo_height() - top - 1
        if bottom < top:
            return ""
        # Use rendered lines so wrapping and a clipped row at either edge cannot add off-screen text.
        first = viewer.index(f"@{left},{top} display linestart")
        last = viewer.index(f"@{left},{bottom} display linestart")
        first_bounds = viewer.bbox(first)
        if first_bounds is None or first_bounds[1] < top:
            first = viewer.index(f"{first} + 1 display lines display linestart")
        last_bounds = viewer.bbox(last)
        line_height = int(viewer.tk.call("font", "metrics", viewer.cget("font"), "-linespace"))
        if last_bounds is None or last_bounds[3] < line_height:
            if viewer.compare(last, "<=", first):
                return ""
            last = viewer.index(f"{last} - 1 display lines display linestart")
        return viewer.get(first, f"{last} display lineend").strip()

    def clear_screen(self) -> None:
        self.finishing_capture = False
        if self.listening and self.capture is not None:
            self.resume_capture_after_clear = True
            self.listening = False
            self.capture.stop()
            self.audio_status.set("正在重新开始转写")
        if self.active_answer is not None:
            self.active_answer.cancel.set()
            self.active_answer = None
        self.recent_answers.clear()
        self._update_context_status()
        self.last_automatic = 0.0
        self.last_question = ""
        self.last_automatic_ignored = False
        self._replace_text(self.transcript_view, "")
        self.transcript_view.mark_set("partial_start", "1.0")
        self._replace_text(self.answer_view, "")
        self.question.delete(0, "end")
        self._show_excerpts([])
        for window in self.root.winfo_children():
            if isinstance(window, tk.Toplevel) and window is not self.floating_ball:
                window.destroy()
        self.answer_status.set("已清屏，可以输入问题或等待新转写")
        self._update_controls()
        self._schedule_preparation()

    def _open_knowledge(self) -> None:
        try:
            KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(KNOWLEDGE_DIR)
        except OSError as error:
            self.knowledge_status.set(f"无法打开资料目录 · {error}")

    def _index_knowledge(self) -> None:
        self.knowledge_status.set("正在载入资料")
        self.index_button.configure(state="disabled")

        def index():
            try:
                self.events.put(("knowledge", *load_knowledge(KNOWLEDGE_DIR)))
            except OSError as error:
                self.events.put(("knowledge", None, 0, [str(error)]))

        Thread(target=index, name="InterviewMaster knowledge", daemon=True).start()

    def _view_excerpt(self) -> None:
        if not self.excerpts or self.closing.is_set():
            return
        number = max(self.evidence.current(), 0)
        excerpt = self.excerpts[number]
        window = tk.Toplevel(self.root, background=PANEL)
        window.title(excerpt.source)
        window.geometry("620x350")
        window.transient(self.root)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(2, weight=1)
        ttk.Label(window, text=excerpt.source, style="Section.TLabel", wraplength=590).grid(
            row=0, column=0, sticky="w", padx=14, pady=12,
        )
        self._replace_text(self._text_area(window), excerpt.text)

    def _connect(self) -> None:
        if self.connecting or self.active_answer is not None or self.closing.is_set():
            return
        self.connecting = True
        self.codex_status.set("Codex · 正在连接")
        self.jobs.put("connect")
        self._update_controls()
        self._schedule_preparation()

    def _selected_model(self) -> str:
        selected = self.model_name.get().strip()
        return "" if selected == DEFAULT_MODEL else selected

    def _update_model_options(self, *_trace_args) -> None:
        info = self.model_catalog.get(self._selected_model() or self.default_model)
        options = [FOLLOW_CODEX, STANDARD_SPEED]
        if info is None or info.fast_tier is not None:
            options.append(FAST_SPEED)
        if info is not None and info.ultrafast_tier is not None:
            options.append(ULTRAFAST_SPEED)
        self.speed_choice.configure(values=options)
        if self.speed_name.get() not in options:
            self.speed_name.set(STANDARD_SPEED)
        speed = self.speed_name.get()
        if len(options) == 2:
            self.model_hint.set("此模型可选跟随 Codex 或标准速度")
        elif speed in {FAST_SPEED, ULTRAFAST_SPEED}:
            self.model_hint.set(f"{speed} 可能消耗更多 Codex 额度")
        else:
            self.model_hint.set("可直接输入模型 ID")
        self._schedule_preparation()

    def _schedule_preparation(self) -> None:
        if self.prepare_timer is not None:
            self.root.after_cancel(self.prepare_timer)
            self.prepare_timer = None
        if self.connected and not self.connecting and self.active_answer is None and not self.closing.is_set():
            self.prepare_timer = self.root.after(200, self._prepare_next_answer)

    def _prepare_next_answer(self) -> None:
        self.prepare_timer = None
        selection = (self._selected_model(), SPEED_OPTIONS[self.speed_name.get()])
        self.jobs.put(selection)

    def _update_context_status(self) -> None:
        if self.answer_settings.continue_context:
            scope = f"延续问答 · {len(self.recent_answers)}/{RECENT_ANSWER_LIMIT} 轮"
        else:
            scope = "问答上下文已关闭"
        self.context_status.set(f"本机转写 · 转写只取可见文字   |   {scope}")

    def _edit_answer_settings(self) -> None:
        window = tk.Toplevel(self.root, background=PANEL)
        window.title("回答设置")
        window.geometry("560x350")
        window.minsize(480, 330)
        window.transient(self.root)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(2, weight=1)

        ttk.Label(window, text="回答要求", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=15, pady=(14, 5),
        )
        ttk.Label(window, text="可填写面试领域、个人背景和表达偏好。已保存的要求会随每次提问发送给 Codex。",
                  style="Panel.TLabel", wraplength=440).grid(row=1, column=0, sticky="w", padx=15, pady=(0, 10))
        editor = self._text_area(window, editable=True)
        editor.insert("1.0", self.answer_settings.requirements)

        options = ttk.Frame(window, style="Panel.TFrame")
        options.grid(row=3, column=0, sticky="ew", padx=15)
        continue_context = tk.BooleanVar(window, value=self.answer_settings.continue_context)
        ttk.Checkbutton(options, text=f"延续最近 {RECENT_ANSWER_LIMIT} 轮问答", variable=continue_context,
                        style="Panel.TCheckbutton").pack(side="left")
        ttk.Label(options, text="清屏或更改设置会重置问答上下文", style="Panel.TLabel").pack(side="right")

        actions = ttk.Frame(window, style="Panel.TFrame")
        actions.grid(row=4, column=0, sticky="ew", padx=15, pady=(8, 13))
        error = tk.StringVar(window)
        ttk.Label(actions, textvariable=error, style="PanelAlert.TLabel").pack(side="left", fill="x", expand=True)

        def save() -> None:
            requirements = editor.get("1.0", "end-1c").strip()
            if len(requirements) > MAX_REQUIREMENTS_LENGTH:
                error.set(f"回答要求最多 {MAX_REQUIREMENTS_LENGTH:,} 字")
                return
            updated = AnswerSettings(requirements, continue_context.get())
            try:
                updated.save(self.answer_settings_path)
            except OSError as save_error:
                messagebox.showerror("保存回答设置失败", str(save_error), parent=window)
                return
            if updated != self.answer_settings:
                self.answer_settings = updated
                self.recent_answers.clear()
                if self.active_answer is not None:
                    self.active_answer.retain_in_context = False
                self._update_context_status()
            window.destroy()

        ttk.Button(actions, text="保存", command=save, style="Primary.TButton").pack(side="right")
        ttk.Button(actions, text="取消", command=window.destroy, style="Quiet.TButton").pack(side="right", padx=(0, 7))
        window.bind("<Escape>", lambda _event: window.destroy())
        window.grab_set()
        editor.focus_set()

    def _submit_question(self, _event=None) -> str:
        question = self.question.get().strip()
        if question and self._ask(question):
            self.question.delete(0, "end")
        elif not question:
            self.answer_status.set("请输入面试题")
        return "break"

    def _ask(self, question: str = "", automatic: bool = False) -> bool:
        started_at = monotonic()
        if self.active_answer is not None or self.closing.is_set():
            return False
        if len(question) > 1200:
            self.answer_status.set("请将问题缩短至 1,200 字以内")
            return False
        visible = self._visible_transcript()
        if not question and not visible:
            self.answer_status.set("转写区当前没有可见文字，可以手动输入问题")
            return False
        label = question or visible.splitlines()[-1]
        excerpts = self.knowledge.search(label)
        settings = self.answer_settings
        prompt = build_prompt(
            question, visible, automatic=automatic, requirements=settings.requirements,
            recent_answers=self.recent_answers if settings.continue_context else (),
        )
        self.active_answer = AnswerRequest(
            label, prompt, excerpts, automatic, explicit_question=bool(question),
            model=self._selected_model(), speed=SPEED_OPTIONS[self.speed_name.get()],
            started_at=started_at, retain_in_context=settings.continue_context,
        )
        if question:
            self._show_excerpts(excerpts)
            self._replace_text(self.answer_view, "")
        self.answer_status.set("正在等待 Codex 回答" if question else "正在判断面试问题")
        self._update_controls()
        self._schedule_preparation()
        self.jobs.put(self.active_answer)
        return True

    def _show_excerpts(self, excerpts: list[Evidence]) -> None:
        self.excerpts = excerpts
        sources = Counter(excerpt.source for excerpt in excerpts)
        positions: Counter[str] = Counter()
        labels = []
        for excerpt in excerpts:
            source = excerpt.source
            positions[source] += 1
            label = f"{source} · 片段 {positions[source]}" if sources[source] > 1 else source
            labels.append(label)
        self.evidence.configure(values=labels)
        if excerpts:
            self.evidence.current(0)
            self.reference_area.grid()
        else:
            self.evidence.set("")
            self.reference_area.grid_remove()

    @staticmethod
    def _replace_text(viewer: tk.Text, text: str) -> None:
        viewer.configure(state="normal")
        viewer.delete("1.0", "end")
        viewer.insert("1.0", text)
        viewer.configure(state="disabled")

    def cancel_answer(self) -> None:
        if self.active_answer is not None:
            self.active_answer.cancel.set()
            self.answer_status.set("正在取消回答")
            self._update_controls()

    def _model_loop(self) -> None:
        server = CodexAppServer()
        try:
            while not self.closing.is_set():
                job = self.jobs.get()
                if job is None or self.closing.is_set():
                    break
                if job == "connect":
                    try:
                        server.connect(self.closing)
                        try:
                            catalog, default_model = server.list_models(self.closing)
                        except AppServerError:
                            catalog, default_model = None, None
                        self.events.put(("connection", "", catalog, default_model))
                    except AnswerCancelled:
                        break
                    except Exception as error:
                        self.events.put(("connection", str(error), None, None))
                    continue

                if isinstance(job, tuple):
                    if self.jobs.empty():
                        model, speed = job
                        try:
                            server.prepare(self.closing, model=model, speed=speed)
                        except AnswerCancelled:
                            break
                        except Exception:
                            # The submitted question retries preparation and can report an error.
                            pass
                    continue

                def stream(text: str):
                    visible = text.lstrip()
                    if not visible:
                        return
                    if not job.explicit_question and (
                        NO_INTERVIEW_QUESTION.startswith(visible) or visible.startswith(NO_INTERVIEW_QUESTION)
                    ):
                        return
                    self.events.put(("answer", job, "text", text))

                try:
                    text, model = server.answer(job.prompt, stream, job.cancel, model=job.model, speed=job.speed)
                    if not job.explicit_question and text.lstrip().startswith(NO_INTERVIEW_QUESTION):
                        self.events.put(("answer", job, "ignored", model))
                    else:
                        self.events.put(("answer", job, "complete", (text, model)))
                except AnswerCancelled:
                    self.events.put(("answer", job, "cancelled", ""))
                except Exception as error:
                    self.events.put(("answer", job, "error", str(error)))
        finally:
            server.close()

    def _answer_event(self, request: AnswerRequest, kind: str, content) -> None:
        if request is not self.active_answer:
            return
        if kind == "text":
            if not request.cancel.is_set():
                if request.first_text is None and content.strip():
                    request.first_text = monotonic() - request.started_at
                    self.answer_status.set(f"正在生成 · 首字 {request.first_text:.1f} 秒")
                    if not request.explicit_question:
                        self._show_excerpts(request.excerpts)
                        self._update_controls()
                self._replace_text(self.answer_view, content)
            return
        self.active_answer = None
        if request.cancel.is_set() or kind == "cancelled":
            if request.explicit_question or request.first_text is not None:
                self._replace_text(self.answer_view, "")
            self.answer_status.set("回答已取消")
        elif kind == "error":
            self.codex_status.set("Codex · 请求失败")
            self.answer_status.set(content)
        else:
            model = content if kind == "ignored" else content[1]
            self.connected = True
            speed_label = SPEED_LABELS.get(request.speed)
            suffix = f" · {speed_label}" if speed_label else ""
            self.codex_status.set(f"Codex · {model}{suffix}")
            if kind == "ignored":
                if request.automatic:
                    self.last_automatic_ignored = True
                self.answer_status.set("当前转写未发现明确的面试问题")
            else:
                answer = content[0]
                total_time = monotonic() - request.started_at
                first_text = request.first_text if request.first_text is not None else total_time
                self.answer_status.set(f"首字 {first_text:.1f} 秒 · 总用时 {total_time:.1f} 秒")
                if request.first_text is None and not request.explicit_question:
                    self._show_excerpts(request.excerpts)
                self._replace_text(self.answer_view, answer)
                self.answers.append((request.question, answer, request.excerpts))
                if request.retain_in_context and answer.strip():
                    # Inferred questions have no exact text returned by the model. Keep the answer as the reference.
                    earlier_question = request.question if request.explicit_question else ""
                    self.recent_answers.append((earlier_question, answer))
                    self._update_context_status()
        self._update_controls()
        if kind != "error" or request.cancel.is_set():
            self._schedule_preparation()

    def _poll(self) -> None:
        # Bound each UI pass so a large burst of tokens cannot block Tk input.
        for _ in range(90):
            try:
                kind, *payload = self.events.get_nowait()
            except Empty:
                break
            if kind == "capture":
                self._capture_event(*payload)
            elif kind == "answer":
                self._answer_event(*payload)
            elif kind == "connection":
                self.connecting = False
                error, catalog, default_model = payload
                self.connected = not error
                self.codex_status.set("Codex · 连接失败" if error else "Codex · ChatGPT 已登录")
                if catalog is not None:
                    choose_preferred = not self.model_catalog and self.model_name.get() == DEFAULT_MODEL
                    self.model_catalog = catalog
                    self.default_model = default_model
                    self.model_choice.configure(values=(DEFAULT_MODEL, *catalog))
                    if choose_preferred and PREFERRED_MODEL in catalog:
                        self.model_name.set(PREFERRED_MODEL)
                    else:
                        self._update_model_options()
                elif not error:
                    self.model_hint.set("模型目录暂不可用，可直接输入模型 ID")
                    self._schedule_preparation()
                if error:
                    self.answer_status.set(error)
                elif self.active_answer is None and not self.answers:
                    self.answer_status.set("输入问题，或从可见转写生成回答")
                self._update_controls()
            elif kind == "devices":
                preferred = self.device_choice.get()
                self.refreshing_devices = False
                self.devices, error = payload
                labels = [device.label for device in self.devices]
                self.device_choice.configure(values=labels)
                if labels:
                    self.device_choice.current(labels.index(preferred) if preferred in labels else 0)
                    self.audio_status.set("等待采音")
                else:
                    self.device_choice.set("")
                    self.audio_status.set(f"未找到设备 · {error}" if error else "未找到音频设备")
                self._update_controls()
            elif kind == "knowledge":
                knowledge, documents, errors = payload
                if knowledge is not None:
                    self.knowledge = knowledge
                self.knowledge_status.set(f"{documents} 份资料" + (f" · 跳过 {len(errors)} 份" if errors else ""))
                self.index_button.configure(state="normal")
        if not self.closing.is_set():
            self.root.after(15 if self.active_answer is not None else 45, self._poll)

    def _export(self) -> None:
        if not self.transcript and not self.answers:
            self.answer_status.set("暂无可导出的转写或回答")
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="导出复盘", defaultextension=".md",
            initialfile=f"InterviewMaster-{datetime.now():%Y%m%d-%H%M%S}.md",
            filetypes=[("Markdown", "*.md")],
        )
        if not path:
            return
        text = ["# InterviewMaster 复盘", "", "## 转写", ""]
        text.extend(f"- {line.clock} · {line.source} · {line.text}" for line in self.transcript)
        text.extend(("", "## 回答", ""))
        for number, (question, answer, excerpts) in enumerate(self.answers, 1):
            text.extend((f"### {number}. {question}", "", answer, ""))
            if excerpts:
                text.extend(("本地相关资料", ""))
                text.extend(f"- {excerpt.source}" for excerpt in excerpts)
            text.append("")
        try:
            Path(path).write_text("\n".join(text), encoding="utf-8")
        except OSError as error:
            messagebox.showerror("导出失败", str(error), parent=self.root)
        else:
            self.answer_status.set(f"复盘已导出 · {Path(path).name}")

    def _hide_main_window(self) -> None:
        self._restore_zoomed = self.root.state() == "zoomed"
        self.root.withdraw()

    def _show_main_window(self) -> None:
        if self.closing.is_set():
            return
        if self._restore_zoomed:
            self.root.state("zoomed")
            self._restore_zoomed = False
        else:
            self.root.deiconify()
        self.root.lift()
        self.question.focus_force()
        if self.floating_ball is not None:
            self.floating_ball.lift()

    def close(self) -> None:
        if self.closing.is_set():
            return
        self.closing.set()
        self.finishing_capture = False
        self._schedule_preparation()
        if self.capture is not None:
            self.capture.stop()
        if self.active_answer is not None:
            self.active_answer.cancel.set()
        self.jobs.put(None)
        if self.floating_ball is not None:
            self.floating_ball.destroy()
            self.floating_ball = None
        self.root.withdraw()
        self._finish_close()

    def _finish_close(self) -> None:
        if self.worker.is_alive() or (self.capture is not None and self.capture.is_alive()):
            self.root.after(45, self._finish_close)
        else:
            self.root.destroy()
