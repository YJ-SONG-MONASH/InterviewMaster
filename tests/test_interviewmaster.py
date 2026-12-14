from collections import deque
import json
from pathlib import Path
from queue import Queue, SimpleQueue
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from interviewmaster.answer_settings import AnswerSettings
from interviewmaster.codex_server import (
    INSTRUCTIONS, MEETING_SUMMARY_INSTRUCTIONS, AnswerCancelled, AppServerError, CodexAppServer, CodexModel,
)
from interviewmaster.context import NO_INTERVIEW_QUESTION, Evidence, KnowledgeBase, TranscriptLine, looks_like_question


class QuestionAndRetrievalTests(unittest.TestCase):
    def test_open_ended_interview_questions(self):
        self.assertTrue(looks_like_question("请介绍一下你最熟悉的项目"))
        self.assertTrue(looks_like_question("Walk me through your resume"))
        self.assertTrue(looks_like_question("好的，接下来请介绍一下你的项目"))
        self.assertTrue(looks_like_question("GOOD MORNING COULD YOU EXPLAIN HOW YOU DEBUG TIMEOUTS"))
        self.assertFalse(looks_like_question("接下来我们讨论一下如何部署"))

    def test_skips_obvious_call_checks_but_keeps_a_question_after_a_check(self):
        for text in ("你能听到我吗？", "CAN YOU HEAR ME?", "Can you see my screen?", "How are you?"):
            with self.subTest(text=text):
                self.assertFalse(looks_like_question(text))
        self.assertTrue(looks_like_question("Can you hear me? Could you explain how you tune DNS caching?"))

    def test_single_document_exact_match(self):
        excerpt = Evidence("resume.md", "Kubernetes")
        self.assertEqual(KnowledgeBase([excerpt]).search("Kubernetes"), [excerpt])


class AppServerStreamTests(unittest.TestCase):
    def test_buffers_early_deltas_but_filters_commentary_and_other_turns(self):
        server = CodexAppServer()
        target = {"threadId": "thread-1", "turnId": "turn-1"}
        notifications = deque([
            {"method": "item/started", "params": {**target, "item": {
                "type": "agentMessage", "id": "pending", "phase": "commentary",
            }}},
            {"method": "item/agentMessage/delta", "params": {
                **target, "itemId": "pending", "delta": "One moment",
            }},
            {"method": "item/agentMessage/delta", "params": {
                **target, "turnId": "different-turn", "itemId": "foreign", "delta": "Ignore",
            }},
            {"method": "item/agentMessage/delta", "params": {
                **target, "itemId": "answer", "delta": "Three",
            }},
            {"method": "item/completed", "params": {**target, "item": {
                "type": "agentMessage", "id": "answer", "phase": "final_answer", "text": "Three replicas.",
            }}},
            {"method": "turn/completed", "params": {
                "threadId": "thread-1", "turn": {"id": "turn-1", "status": "completed"},
            }},
        ])
        updates = []
        self.assertEqual(
            server._collect("thread-1", "turn-1", notifications, updates.append, Event()),
            "Three replicas.",
        )
        self.assertEqual(updates, ["Three", "Three replicas."])

    def test_cancel_interrupts_active_turn(self):
        server = CodexAppServer()
        cancel = Event()
        cancel.set()
        with patch.object(server, "_request") as request:
            with self.assertRaises(AnswerCancelled):
                server._collect("thread-1", "turn-1", deque(), lambda _text: None, cancel)
        request.assert_called_once_with(
            "turn/interrupt", {"threadId": "thread-1", "turnId": "turn-1"}, timeout=2,
        )

    def test_acknowledged_interrupt_preserves_the_connection(self):
        server = CodexAppServer()
        server._directory = SimpleNamespace(name="scratch")
        server._process = object()
        cancel = Event()

        def reply(method, _params, **_options):
            if method == "thread/start":
                return {"thread": {"id": "thread-1", "ephemeral": True}, "model": "sample",
                        "approvalPolicy": "never", "sandbox": {"type": "readOnly"}}
            if method == "turn/start":
                cancel.set()
                return {"turn": {"id": "turn-1"}}
            return {}

        with (patch.object(server, "connect"), patch.object(server, "close") as close,
              patch.object(server, "_request", side_effect=reply) as request):
            with self.assertRaises(AnswerCancelled):
                server.answer("question", lambda _text: None, cancel)

        self.assertEqual([entry.args[0] for entry in request.call_args_list],
                         ["thread/start", "turn/start", "turn/interrupt", "thread/unsubscribe"])
        close.assert_not_called()


class ModelSelectionTests(unittest.TestCase):
    def test_reads_each_page_of_model_catalog(self):
        server = CodexAppServer()
        pages = [
            {"nextCursor": "next", "data": [{
                "model": "current-model", "isDefault": True,
                "serviceTiers": [{"id": "priority", "name": "Fast"}, {"id": "ultrafast", "name": "Ultrafast"}],
                "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
            }]},
            {"nextCursor": None, "data": [{
                "model": "older-hidden-model", "hidden": True, "additionalSpeedTiers": ["fast"],
                "supportedReasoningEfforts": [{"reasoningEffort": "medium"}],
            }]},
        ]
        with patch.object(server, "connect"), patch.object(server, "_request", side_effect=pages) as request:
            models, default_model = server.list_models()
        params = {"modelProvider": "openai", "includeHidden": True, "limit": 100}
        self.assertEqual(request.call_args_list, [
            call("model/list", params, cancel=None),
            call("model/list", {**params, "cursor": "next"}, cancel=None),
        ])
        self.assertEqual(default_model, "current-model")
        self.assertEqual(models, {
            "current-model": CodexModel("priority", True, "ultrafast"),
            "older-hidden-model": CodexModel("priority", False),
        })

    def test_routes_model_and_speed_for_each_answer(self):
        server = CodexAppServer(model="configured-model")
        server._directory = SimpleNamespace(name="scratch")
        server._models["catalog-model"] = CodexModel("tier-from-catalog", True, "ultrafast-from-catalog")
        cases = (
            ("catalog-model", "fast", "catalog-model", "tier-from-catalog", "low"),
            ("catalog-model", "ultrafast", "catalog-model", "ultrafast-from-catalog", "low"),
            ("other-model", "standard", "other-model", "default", None),
            ("", None, None, None, None),
            (None, None, "configured-model", None, None),
            ("typed-model", "fast", "typed-model", "priority", None),
        )
        for selected, speed, expected_model, expected_tier, effort in cases:
            with self.subTest(selected=selected, speed=speed):
                thread = {
                    "thread": {"id": "thread-1", "ephemeral": True},
                    "model": expected_model or "server-default",
                    "approvalPolicy": "never", "sandbox": {"type": "readOnly"},
                }
                responses = [thread, {"turn": {"id": "turn-1"}}]
                with (patch.object(server, "connect"),
                      patch.object(server, "_request", side_effect=responses) as request,
                      patch.object(server, "_collect", return_value="Ready")):
                    self.assertEqual(
                        server.answer("sample", lambda _text: None, Event(), model=selected, speed=speed),
                        ("Ready", thread["model"]),
                    )
                thread_params, turn_params = (entry.args[1] for entry in request.call_args_list)
                self.assertEqual(thread_params.get("model"), expected_model)
                if expected_model:
                    self.assertIs(thread_params["allowProviderModelFallback"], False)
                self.assertEqual(thread_params.get("serviceTier"), expected_tier)
                self.assertEqual(thread_params["config"].get("model_reasoning_effort"), effort)
                self.assertEqual(turn_params.get("serviceTierForTurn"), expected_tier)
                self.assertEqual(turn_params.get("effort"), effort)

    def test_known_unsupported_speed_is_rejected_before_sending_prompt(self):
        server = CodexAppServer()
        server._directory = SimpleNamespace(name="scratch")
        server._models["standard-model"] = CodexModel(None, False)
        thread = {
            "thread": {"id": "thread-1", "ephemeral": True},
            "model": "standard-model", "approvalPolicy": "never", "sandbox": {"type": "readOnly"},
        }
        with (patch.object(server, "connect"), patch.object(server, "close"),
              patch.object(server, "_request", return_value=thread) as request):
            for speed in ("fast", "ultrafast"):
                with self.subTest(speed=speed), self.assertRaises(AppServerError):
                    server.answer("sample", lambda _text: None, Event(), model="standard-model", speed=speed)
        request.assert_not_called()

    def test_prepared_thread_is_empty_and_used_for_only_one_answer(self):
        server = CodexAppServer()
        server._directory = SimpleNamespace(name="scratch")

        def thread(number):
            return {
                "thread": {"id": f"thread-{number}", "ephemeral": True},
                "model": "selected-model", "approvalPolicy": "never", "sandbox": {"type": "readOnly"},
            }

        responses = [thread(1), {"turn": {"id": "turn-1"}}, thread(2), {"turn": {"id": "turn-2"}}]
        cancel = Event()
        with (patch.object(server, "connect"),
              patch.object(server, "_request", side_effect=responses) as request,
              patch.object(server, "_collect", return_value="Ready")):
            server.prepare(cancel, model="selected-model", speed="ultrafast")
            server.prepare(cancel, model="selected-model", speed="ultrafast")
            self.assertEqual([entry.args[0] for entry in request.call_args_list], ["thread/start"])

            server.answer("first question", lambda _text: None, cancel, model="selected-model", speed="ultrafast")
            server.answer("second question", lambda _text: None, cancel, model="selected-model", speed="ultrafast")

        turns = [entry.args[1] for entry in request.call_args_list if entry.args[0] == "turn/start"]
        self.assertEqual([turn["threadId"] for turn in turns], ["thread-1", "thread-2"])
        self.assertEqual([turn["input"][0]["text"] for turn in turns], ["first question", "second question"])

    def test_summary_replaces_a_prepared_interview_thread_with_summary_instructions(self):
        server = CodexAppServer()
        server._directory = SimpleNamespace(name="scratch")
        modes = []

        def reply(method, options, **_):
            if method == "thread/start":
                modes.append(options["baseInstructions"])
                return {
                    "thread": {"id": f"thread-{len(modes)}", "ephemeral": True},
                    "model": "sol", "approvalPolicy": "never", "sandbox": {"type": "readOnly"},
                }
            if method == "turn/start":
                return {"turn": {"id": "turn-1"}}
            return {}

        with (patch.object(server, "connect"), patch.object(server, "_request", side_effect=reply),
              patch.object(server, "_collect", return_value="纪要") as collect):
            server.prepare(Event(), model="sol", speed="fast")
            answer, _ = server.answer("会议转写", lambda _text: None, Event(), model="sol", speed="fast",
                                      meeting_summary=True)
        self.assertEqual(modes, [INSTRUCTIONS, MEETING_SUMMARY_INSTRUCTIONS])
        self.assertEqual(collect.call_args.args[0], "thread-2")
        self.assertEqual(answer, "纪要")


class QuestionFilteringTests(unittest.TestCase):
    def test_inferred_question_skip_stays_hidden_throughout_the_stream(self):
        from interviewmaster.ui import AnswerRequest, InterviewMaster

        app = InterviewMaster.__new__(InterviewMaster)
        app.jobs = Queue()
        app.events = SimpleQueue()
        app.closing = Event()
        inferred = AnswerRequest("last line", "inferred", [], True, False, "sol", "ultrafast")
        explicit = AnswerRequest("typed question", "explicit", [], False, True, "sol", "ultrafast")
        for job in (inferred, explicit, None):
            app.jobs.put(job)

        def reply(_prompt, stream, _cancel, **_settings):
            for fragment in (" ", " [", "[[NO_INTERVIEW", NO_INTERVIEW_QUESTION):
                stream(fragment)
            return NO_INTERVIEW_QUESTION, "sol"

        with patch("interviewmaster.ui.CodexAppServer") as server:
            server.return_value.answer.side_effect = reply
            app._model_loop()
        self.assertEqual(app.events.get_nowait(), ("answer", inferred, "ignored", "sol"))
        self.assertEqual([app.events.get_nowait()[2] for _ in range(4)],
                         ["text", "text", "text", "complete"])
        self.assertTrue(app.events.empty())

    def test_meeting_worker_reads_selected_files_and_streams_a_summary(self):
        from interviewmaster.ui import InterviewMaster, MeetingSummaryRequest

        app = InterviewMaster.__new__(InterviewMaster)
        app.summary_jobs = Queue()
        app.events = SimpleQueue()
        app.closing = Event()
        with TemporaryDirectory() as directory:
            selected = Path(directory) / "议程.md"
            selected.write_text("讨论测试计划", encoding="utf-8")
            (selected.parent / "private.txt").write_text("Unselected material", encoding="utf-8")
            request = MeetingSummaryRequest("发布准备会", "今天确定了测试计划", (selected,), "sol", "fast")
            app.summary_jobs.put(request)
            app.summary_jobs.put(None)

            def reply(_prompt, stream, _cancel, **_settings):
                stream("讨论要点")
                return "讨论要点：确认测试计划", "sol"

            with patch("interviewmaster.ui.CodexAppServer") as server:
                answer = server.return_value.answer
                answer.side_effect = reply
                app._summary_loop()
                prompt = json.loads(answer.call_args.args[0].split("\n", 1)[1])
                self.assertEqual(prompt, {
                    "会议背景": "发布准备会",
                    "会议转写": "今天确定了测试计划",
                    "会议资料": [{"来源": "议程.md", "内容": "讨论测试计划"}],
                })
                self.assertEqual(answer.call_args.kwargs, {"model": "sol", "speed": "fast", "meeting_summary": True})
        self.assertEqual(app.events.get_nowait(), ("meeting_summary", request, "text", "讨论要点"))
        self.assertEqual(app.events.get_nowait(), ("meeting_summary", request, "complete", ("讨论要点：确认测试计划", "sol")))


class ScreenContextTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk

        from interviewmaster.ui import InterviewMaster

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.root = root
        settings_directory = TemporaryDirectory()
        self.addCleanup(settings_directory.cleanup)
        self.settings_path = Path(settings_directory.name) / "answer-settings.json"
        with (patch.object(InterviewMaster, "_model_loop"), patch.object(InterviewMaster, "_connect"),
              patch.object(InterviewMaster, "_index_knowledge"), patch.object(InterviewMaster, "_refresh_devices"),
              patch.object(root, "after")):
            self.app = InterviewMaster(root, answer_settings_path=self.settings_path)
        self.addCleanup(self.app.close)
        root.geometry("850x620")
        root.update()

    def _fill_transcript(self):
        viewer = self.app.transcript_view
        lines = ["OLD TOP OVERFLOW"] + [f"filler line {i}" for i in range(80)] + ["VISIBLE BOTTOM"]
        self.app._replace_text(viewer, "\n".join(lines) + "\n")
        viewer.mark_set("partial_start", "end-1c")
        viewer.yview_moveto(1)
        self.root.update()

    def test_copy_transcript_uses_selection_or_current_buffer(self):
        app = self.app
        self._fill_transcript()
        viewer = app.transcript_view
        app._show_transcript(partial="实时字幕")
        app.transcript.append(TranscriptLine("test", "ARCHIVED TRANSCRIPT", "12:00:00"))
        self.assertNotIn("OLD TOP OVERFLOW", app._visible_transcript())
        with (patch.object(self.root, "clipboard_clear") as clear,
              patch.object(self.root, "clipboard_append") as append):
            viewer.tag_add("sel", "end-5c", "end-1c")
            app.copy_transcript_button.invoke()
            clear.assert_called_once_with()
            append.assert_called_once_with("实时字幕")
            self.assertEqual(app.copy_transcript_button["text"], "已复制")

            viewer.tag_remove("sel", "1.0", "end")
            app.copy_transcript_button.invoke()
            copied = append.call_args.args[0]
            self.assertIn("OLD TOP OVERFLOW", copied)
            self.assertTrue(copied.endswith("实时字幕"))
            self.assertNotIn("ARCHIVED TRANSCRIPT", copied)

            app.clear_button.invoke()
            app.copy_transcript_button.invoke()
            self.assertEqual(clear.call_count, 2)
            self.assertEqual(append.call_count, 2)
            self.assertEqual(app.copy_transcript_button["text"], "暂无文字")

    def test_meeting_summary_uses_all_current_transcript_and_only_joins_answers_when_enabled(self):
        app = self.app
        self._fill_transcript()
        app.transcript.append(TranscriptLine("test", "ARCHIVED TRANSCRIPT", "12:00:00"))
        panel = app.meeting_panel
        background = app.meeting_inputs.background_view
        background.insert("1.0", "发布准备会")
        self.assertTrue(panel.context_button.instate(["disabled"]))
        for area in (background, panel.summary_view, app.answer_requirements_view, app.answer_view, app.transcript_view):
            self.assertIs(area.winfo_toplevel(), self.root)
            self.assertTrue(area.winfo_viewable())

        with patch.object(app, "_schedule_preparation"), patch.object(app, "_summary_loop"):
            panel.generate_button.invoke()
            request = app.summary_jobs.get_nowait()
            self.assertIn("OLD TOP OVERFLOW", request.transcript)
            self.assertNotIn("ARCHIVED TRANSCRIPT", request.transcript)
            self.assertTrue(app._ask("什么时候发布？"))
            question = app.jobs.get_nowait()
            self.assertNotIn("会议上下文", question.prompt)
            app._answer_event(question, "cancelled", "")
            background.delete("1.0", "end")
            app._meeting_summary_event(request, "text", "排期")
            self.assertEqual(panel.summary_view.get("1.0", "end-1c"), "排期")
            app._meeting_summary_event(request, "complete", ("会上决定周五测试。", "sol"))
            review_path = self.settings_path.with_name("review.md")
            with patch("interviewmaster.ui.filedialog.asksaveasfilename", return_value=str(review_path)):
                app._export()
            self.assertIn("## 会议总结\n\n会上决定周五测试。", review_path.read_text(encoding="utf-8"))
            self.assertFalse(panel.use_context.get())
            self.assertTrue(app._ask("什么时候测试？"))
            question = app.jobs.get_nowait()
            self.assertNotIn("会议上下文", question.prompt)
            app._answer_event(question, "cancelled", "")

            panel.context_button.invoke()
            self.assertIn("已加入会议总结", app.context_status.get())
            self.assertTrue(app._ask("什么时候测试？"))
            question = app.jobs.get_nowait()
            payload = json.loads(question.prompt.split("\n", 1)[1])
            self.assertEqual(payload["会议上下文"], {
                "会议背景": "发布准备会", "会议总结": "会上决定周五测试。",
            })
            self.assertNotIn("OLD TOP OVERFLOW", payload["可见转写"])
            app._answer_event(question, "complete", ("周五测试。", "sol"))
            panel.context_button.invoke()
            self.assertFalse(app.recent_answers)

            panel.generate_button.invoke()
            pending = app.summary_jobs.get_nowait()
            app.clear_button.invoke()
            self.assertTrue(pending.cancel.is_set())
            self.assertTrue(panel.winfo_viewable())
            self.assertEqual(panel.summary_view.get("1.0", "end-1c"), "")
            app._meeting_summary_event(pending, "complete", ("旧纪要", "sol"))
            self.assertIsNone(app.meeting_summary)
            self.assertTrue(app._ask("新的问题"))
            self.assertNotIn("会议上下文", app.jobs.get_nowait().prompt)
            self.assertEqual(len(app.answers), 1)

    def test_auto_summary_schedules_each_minute_and_only_submits_new_finalized_transcript(self):
        app = self.app
        app.capture = SimpleNamespace(device=SimpleNamespace(kind="test"), stop=Mock(), is_alive=lambda: False)
        app.capture_id = 1
        app.listening = True
        self.assertTrue(app.meeting_panel.auto_update.get())

        def tick():
            self.root.after_cancel(app.summary_timer)
            app._auto_summary_tick()

        with (patch.object(app, "_summary_loop"), patch.object(app, "_schedule_preparation"),
              patch.object(self.root, "after", wraps=self.root.after) as schedule):
            app._update_controls()
            schedule.assert_called_with(60_000, app._auto_summary_tick)
            app._capture_event(1, "partial", "尚未定稿")
            tick()
            self.assertTrue(app.summary_jobs.empty())

            app._capture_event(1, "final", "会议确定了第一项决定。")
            app._capture_event(1, "partial", "正在识别的句子")
            tick()
            first = app.summary_jobs.get_nowait()
            self.assertIn("第一项决定", first.transcript)
            self.assertNotIn("正在识别的句子", first.transcript)

            app._capture_event(1, "final", "会议确定了第二项决定。")
            tick()
            self.assertTrue(app.summary_jobs.empty())
            app._meeting_summary_event(first, "complete", ("第一项决定", "sol"))
            app.meeting_panel.context_button.invoke()
            self.assertTrue(app._ask("已经决定了什么？"))
            question = app.jobs.get_nowait()
            tick()
            second = app.summary_jobs.get_nowait()
            self.assertIn("第一项决定", second.transcript)
            self.assertIn("第二项决定", second.transcript)
            self.assertIn("第一项决定", question.prompt)
            app._answer_event(question, "complete", ("第一项决定已经确认。", "sol"))
            app._meeting_summary_event(second, "complete", ("两项决定已确认", "sol"))
            self.assertEqual(len(app.recent_answers), 1)
            tick()
            self.assertTrue(app.summary_jobs.empty())

            app.meeting_panel.auto_button.invoke()
            self.assertIsNone(app.summary_timer)
            app.meeting_panel.auto_button.invoke()
            self.assertIsNotNone(app.summary_timer)
            app.toggle_capture()
            self.assertIsNone(app.summary_timer)

    def test_visible_text_and_clear_define_subsequent_payloads(self):
        app = self.app
        self._fill_transcript()
        app.transcript.append(TranscriptLine("test", "PRIVATE TRANSCRIPT HISTORY", "12:00:00"))
        app.answers.append(("old question", "PRIVATE PREVIOUS ANSWER", []))
        app.knowledge = KnowledgeBase([Evidence("private.md", "VISIBLE BOTTOM PRIVATE DOCUMENT")])
        app.ask_latest_button.invoke()
        request = app.jobs.get_nowait()
        self.assertIn("VISIBLE BOTTOM", request.prompt)
        for hidden in ("OLD TOP OVERFLOW", "PRIVATE TRANSCRIPT HISTORY", "PRIVATE PREVIOUS ANSWER", "PRIVATE DOCUMENT"):
            self.assertNotIn(hidden, request.prompt)
        self.assertEqual(json.loads(request.prompt.split("\n", 1)[1])["手动问题"], "")
        self.assertTrue(request.excerpts)

        app.question.insert(0, "discard this draft")
        app._answer_event(request, "text", "discard this answer")
        app.clear_button.invoke()
        self.assertTrue(request.cancel.is_set())
        self.assertEqual(app._visible_transcript(), "")
        self.assertEqual(app.question.get(), "")
        self.assertEqual(app.evidence.get(), "")
        app._answer_event(request, "complete", ("stale answer", "old-model"))
        self.assertEqual(app.answer_view.get("1.0", "end-1c"), "")
        self.assertEqual(len(app.transcript), 1)
        self.assertEqual(len(app.answers), 1)
        app.ask_latest_button.invoke()
        self.assertTrue(app.jobs.empty())

        app.question.insert(0, "next explicit question")
        app.ask_button.invoke()
        request = app.jobs.get_nowait()
        self.assertEqual(json.loads(request.prompt.split("\n", 1)[1]), {
            "手动问题": "next explicit question", "可见转写": "",
        })

    def test_recent_answers_follow_manual_and_transcribed_questions_and_clear_with_the_screen(self):
        app = self.app
        with patch.object(app, "_schedule_preparation"):
            for index in range(4):
                app.question.insert(0, f"缓存问题 {index}")
                app.ask_button.invoke()
                request = app.jobs.get_nowait()
                answer = "Redis 缓存 " + ("数据" * 400 if index == 3 else str(index))
                app._answer_event(request, "complete", (answer, "sol"))

            app.ask_latest_button.invoke()
            self.assertTrue(app.jobs.empty())
            self.assertTrue(app._ask("取消的追问"))
            cancelled = app.jobs.get_nowait()
            app.cancel_button.invoke()
            app._answer_event(cancelled, "complete", ("已取消回答", "sol"))

            self._fill_transcript()
            app.ask_latest_button.invoke()
            request = app.jobs.get_nowait()
            payload = json.loads(request.prompt.split("\n", 1)[1])
            self.assertEqual([turn["问题"] for turn in payload["最近问答"]], [f"缓存问题 {i}" for i in (1, 2, 3)])
            self.assertEqual(len(payload["最近问答"][-1]["回答"]), 700)
            self.assertIn("VISIBLE BOTTOM", payload["可见转写"])
            self.assertNotIn("OLD TOP OVERFLOW", request.prompt)
            self.assertNotIn("已取消回答", request.prompt)
            app._answer_event(request, "complete", ("Redis 的冲突可以用版本号处理。", "sol"))

            app.capture = SimpleNamespace(device=SimpleNamespace(kind="test"), stop=Mock(), is_alive=lambda: False)
            app.capture_id = 1
            app.listening = True
            app.automatic.set(True)
            app._capture_event(1, "final", "那版本号冲突呢")
            automatic = app.jobs.get_nowait()
            payload = json.loads(automatic.prompt.split("\n", 1)[1])
            self.assertTrue(payload["自动提问"])
            self.assertIn("那版本号冲突呢", payload["可见转写"])
            self.assertEqual(payload["最近问答"][-1], {"回答": "Redis 的冲突可以用版本号处理。"})

            app.clear_button.invoke()
            self.assertTrue(automatic.cancel.is_set())
            app._answer_event(automatic, "complete", ("过期的自动回答", "sol"))
            self.assertEqual(len(app.answers), 5)
            self.assertTrue(app._ask("切换领域"))
            following = app.jobs.get_nowait()
            self.assertNotIn("最近问答", json.loads(following.prompt.split("\n", 1)[1]))

    def test_inline_answer_preferences_save_and_reset_in_flight_context(self):
        app = self.app
        requirements = "准备数据库方向的面试。\n用中文回答，每次给一个例子。"
        editor = app.answer_requirements_view
        save = app.save_answer_preferences_button
        with patch.object(app, "_schedule_preparation"):
            self.assertTrue(app._ask("缓存是什么？"))
            first = app.jobs.get_nowait()
            app._answer_event(first, "complete", ("缓存保留可重用的数据。", "sol"))
            self.assertTrue(app._ask("缓存有哪些用途？"))
            pending = app.jobs.get_nowait()
            self.assertTrue(app.answer_context_choice.get())
            editor.insert("1.0", requirements)
            save.invoke()
            self.assertTrue(editor.winfo_viewable())
            self.assertEqual(AnswerSettings.load(self.settings_path), AnswerSettings(requirements, True))

            app._answer_event(pending, "complete", ("旧设置下完成的回答。", "sol"))
            self.assertFalse(app.recent_answers)
            self.assertTrue(app._ask("如何衡量数据库性能？"))
            current = app.jobs.get_nowait()
            payload = json.loads(current.prompt.split("\n", 1)[1])
            self.assertEqual(payload["回答要求"], requirements)
            self.assertNotIn("最近问答", payload)
            app._answer_event(current, "complete", ("观察查询延迟和吞吐量。", "sol"))

            self.assertEqual(editor.get("1.0", "end-1c"), requirements)
            app.answer_context_choice.set(False)
            save.invoke()
            self.assertEqual(AnswerSettings.load(self.settings_path), AnswerSettings(requirements, False))
            self.assertTrue(app._ask("什么是连接池？"))
            question = app.jobs.get_nowait()
            app._answer_event(question, "complete", ("连接池复用数据库连接。", "sol"))
            self.assertFalse(app.recent_answers)
            app.clear_button.invoke()
            self.assertTrue(app._ask("什么是索引？"))
            payload = json.loads(app.jobs.get_nowait().prompt.split("\n", 1)[1])
            self.assertEqual(payload["回答要求"], requirements)
            self.assertNotIn("最近问答", payload)

    def test_auto_answer_waits_for_visible_latest_transcript(self):
        app = self.app
        self._fill_transcript()
        app.transcript_view.yview_moveto(0)
        self.root.update()
        app.capture = SimpleNamespace(device=SimpleNamespace(kind="test"),
                                      stop=lambda: None, is_alive=lambda: False)
        app.capture_id = 1
        app.listening = True
        app.automatic.set(True)
        app._capture_event(1, "final", "How does the invisible question work?")
        self.assertTrue(app.jobs.empty())

        app.transcript_view.yview_moveto(1)
        self.root.update()
        app._capture_event(1, "final", "How does the visible question work?")
        request = app.jobs.get_nowait()
        self.assertTrue(request.automatic)
        self.assertIs(json.loads(request.prompt.split("\n", 1)[1])["自动提问"], True)
        self.assertIn("How does the visible question work?", request.prompt)
        self.assertNotIn("OLD TOP OVERFLOW", request.prompt)

    def test_wrapped_line_does_not_include_its_offscreen_portion(self):
        app = self.app
        viewer = app.transcript_view
        app._replace_text(viewer, "START OF LONG LINE " + "filler " * 500 + " END OF LONG LINE")
        self.root.update()
        viewer.see("end")
        visible_tail = app._visible_transcript()
        self.assertIn("END OF LONG LINE", visible_tail)
        self.assertNotIn("START OF LONG LINE", visible_tail)

        viewer.yview_moveto(0)
        visible_start = app._visible_transcript()
        self.assertIn("START OF LONG LINE", visible_start)
        self.assertNotIn("END OF LONG LINE", visible_start)

    def test_related_material_uses_space_only_when_there_are_matches(self):
        app = self.app
        self.assertFalse(app.reference_area.winfo_ismapped())

        app._show_excerpts([Evidence("example.md", "first excerpt"), Evidence("example.md", "second excerpt")])
        app._update_controls()
        self.root.update_idletasks()
        self.assertTrue(app.reference_area.winfo_ismapped())
        self.assertEqual(tuple(app.evidence["values"]), ("example.md · 片段 1", "example.md · 片段 2"))
        app.evidence.current(1)
        app.evidence.event_generate("<<ComboboxSelected>>")
        self.assertIs(app.evidence_view.winfo_toplevel(), self.root)
        self.assertEqual(app.evidence_view.get("1.0", "end-1c"), "second excerpt")

        app.clear_button.invoke()
        self.root.update_idletasks()
        self.assertFalse(app.reference_area.winfo_ismapped())

    def test_ignored_automatic_turn_keeps_previous_answer_and_allows_the_next_question(self):
        app = self.app
        app._replace_text(app.answer_view, "Previous useful answer")
        app.capture = SimpleNamespace(device=SimpleNamespace(kind="test"),
                                      stop=lambda: None, is_alive=lambda: False)
        app.capture_id = 1
        app.listening = True
        app.automatic.set(True)
        app._capture_event(1, "final", "What would you like for lunch?")
        request = app.jobs.get_nowait()
        app._answer_event(request, "ignored", "sol")
        self.assertEqual(app.answer_view.get("1.0", "end-1c"), "Previous useful answer")
        self.assertIsNone(app.active_answer)
        self.assertEqual(app.answers, [])

        app._capture_event(1, "final", "What would you like for lunch?")
        self.assertTrue(app.jobs.empty())
        app._capture_event(1, "final", "How would you investigate a timeout?")
        self.assertIn("How would you investigate a timeout?", app.jobs.get_nowait().prompt)

    def test_manual_stop_keeps_last_words_without_asking_and_clear_discards_pending_words(self):
        app = self.app
        app.automatic.set(True)
        for clear_before_final in (False, True):
            with self.subTest(clear_before_final=clear_before_final):
                app.capture = SimpleNamespace(device=SimpleNamespace(kind="麦克风"), stop=Mock())
                app.capture_id += 1
                app.listening = True
                count = len(app.transcript)
                app._capture_event(app.capture_id, "partial", "请介绍")
                app.toggle_capture()
                app.capture.stop.assert_called_once_with(finalize=True)
                if clear_before_final:
                    app.clear_button.invoke()
                app._capture_event(app.capture_id, "final", "请介绍你的项目")
                app._capture_event(app.capture_id, "stopped", "")
                self.assertTrue(app.jobs.empty())
                self.assertEqual(len(app.transcript), count + (0 if clear_before_final else 1))
                if clear_before_final:
                    self.assertEqual(app.transcript_view.get("1.0", "end-1c"), "")
                else:
                    self.assertEqual(app.transcript[-1].text, "请介绍你的项目")
                    self.assertIn("请介绍你的项目", app._visible_transcript())


class CaptureStopTests(unittest.TestCase):
    def test_only_manual_stop_drains_and_finalizes_capture_queue(self):
        from interviewmaster.audio import AudioCapture, AudioDevice

        device = AudioDevice(1, "test", "麦克风", 16000, 1)
        for finalize in (True, False):
            with self.subTest(finalize=finalize):
                recognizer = Mock()
                decoder = recognizer.open_stream.return_value
                decoder.feed.return_value = ("final", "queued speech")
                decoder.finish.return_value = "last words"
                publish = Mock()
                capture = AudioCapture(device, recognizer, publish)
                window_audio = Mock()

                def open_stream(**options):
                    stream = Mock()

                    def start_stream():
                        options["stream_callback"](b"\x00\x01", 1, None, 0)
                        capture.stop(finalize=finalize)

                    stream.start_stream.side_effect = start_stream
                    return stream

                window_audio.PyAudio.return_value.open.side_effect = open_stream
                with patch.dict(sys.modules, {"pyaudiowpatch": window_audio}):
                    capture.run()
                finals = [args[1] for args, _ in publish.call_args_list if args[0] == "final"]
                self.assertEqual(finals, ["queued speech", "last words"] if finalize else [])
                self.assertEqual(recognizer.open_stream.call_count, int(finalize))
                self.assertEqual(decoder.finish.call_count, int(finalize))

    def test_stopped_capture_ignores_buffered_transcripts(self):
        from interviewmaster.ui import InterviewMaster

        app = InterviewMaster.__new__(InterviewMaster)
        app.capture_id = 10
        app.listening = False
        app.finishing_capture = False
        app.transcript = []
        app._capture_event(10, "final", "请介绍你的项目")
        self.assertEqual(app.transcript, [])


@unittest.skipUnless(sys.platform == "win32", "floating ball requires Windows")
class FloatingBallTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk

        from interviewmaster.ui import InterviewMaster

        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.root.withdraw()
        with (patch.object(InterviewMaster, "_model_loop"), patch.object(InterviewMaster, "_connect"),
              patch.object(InterviewMaster, "_index_knowledge"), patch.object(InterviewMaster, "_refresh_devices"),
              patch.object(self.root, "after")):
            self.app = InterviewMaster(self.root, with_floating_ball=True)
        self.addCleanup(self.app.close)
        self.root.update()
        self.ball = self.app.floating_ball

    def _click_ball(self):
        self.ball.canvas.event_generate("<ButtonPress-1>", x=26, y=26)
        self.ball.canvas.event_generate("<ButtonRelease-1>", x=26, y=26)
        self.root.update()

    def test_ball_remains_available_when_hiding_and_clearing_the_workspace(self):
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertTrue(self.ball.winfo_viewable())
        self.assertTrue(self.ball.attributes("-topmost"))
        self._click_ball()
        self.assertEqual(self.root.state(), "normal")

        self.root.state("zoomed")
        self.app.question.insert(0, "keep my draft")
        self.app._replace_text(self.app.transcript_view, "visible interview transcript")
        self.root.update()
        self.app.collapse_button.invoke()
        self.root.update()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertTrue(self.ball.winfo_viewable())
        self.assertEqual(self.app._visible_transcript(), "")

        self.app.audio_status.set("采音中 · 测试")
        self.assertEqual(self.ball.canvas.itemcget(self.ball.recording_dot, "state"), "normal")
        self._click_ball()
        self.assertEqual(self.root.state(), "zoomed")
        self.assertEqual(self.app.question.get(), "keep my draft")
        self.assertEqual(self.app._visible_transcript(), "visible interview transcript")

        self.app.clear_button.invoke()
        self.assertTrue(self.ball.winfo_viewable())
        self.assertEqual(self.app._visible_transcript(), "")

    def test_drag_moves_the_ball_without_opening_and_menu_can_exit(self):
        canvas = self.ball.canvas
        left, top = self.ball.winfo_rootx(), self.ball.winfo_rooty()
        canvas.event_generate("<ButtonPress-1>", x=26, y=26, rootx=left + 26, rooty=top + 26)
        canvas.event_generate("<B1-Motion>", x=10, y=33, rootx=left + 10, rooty=top + 33)
        self.root.update()
        canvas.event_generate("<ButtonRelease-1>", x=26, y=26, rootx=left + 10, rooty=top + 33)
        self.root.update()
        self.assertEqual((self.ball.winfo_rootx(), self.ball.winfo_rooty()), (left - 16, top + 7))
        self.assertEqual(self.root.state(), "withdrawn")

        self.ball.menu.invoke("退出 InterviewMaster")
        self.assertTrue(self.app.closing.is_set())
        self.assertIsNone(self.app.floating_ball)
