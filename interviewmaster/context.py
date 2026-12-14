"""Question detection, local document search, and bounded answer context."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

DOCUMENT_TYPES = {".txt", ".md", ".pdf", ".docx"}
NO_INTERVIEW_QUESTION = "[[NO_INTERVIEW_QUESTION]]"
RECENT_ANSWER_LIMIT = 3
MAX_MEETING_TRANSCRIPT_LENGTH = 90_000
MAX_MEETING_BACKGROUND_LENGTH = 4_000
MAX_MEETING_MATERIAL_LENGTH = 32_000
TOKEN_PATTERN = re.compile(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9+#._-]*")
COMMON_TERMS = frozenset("""
    a an the of to and is are what which why how do does can your you me about with in
    请问 请你 怎么 怎样 如何 什么 有没有 是不是 能不能 能否 是否 为什么
""".split())
QUESTION_START = re.compile(
    r"^(?:请(?:你|您)?|麻烦(?:你|您)?|你能|您能)?"
    r"(?:介绍|讲讲|说说|谈谈|聊聊|描述|解释|举个例子|举例|分享|说一下|讲一下|"
    r"如何|怎么|怎样|为什么|何时|哪里|哪些|能否|是否|能不能|有没有|是不是)"
)
QUESTION_WORDS = re.compile(r"(?:你们?|您|请问|我想问).{0,25}(?:如何|怎么|怎样|为什么|什么|哪些|多少|多久|是否|能否)")
FOLLOW_UP_QUESTION = re.compile(r"(?:那(?:么|如果)?|还有|至于|比如)[^，。？！,.!?]{1,24}呢")
ENGLISH_QUESTION = re.compile(
    r"^(?:please )?(?:walk me through|tell me about|describe|explain|give me an example|"
    r"what|why|how|which|when|where|who|can|could|would|should|do|did|does|have|is|are)\b",
    re.IGNORECASE,
)
INTERVIEW_INVITATION = re.compile(
    r"(?:请(?:你|您)?|能不能)(?:简单)?(?:介绍|讲讲|说说|谈谈|描述|解释|举例)|"
    r"\b(?:can|could|would) you (?:describe|explain|tell me|walk me through|give me an example)\b",
    re.IGNORECASE,
)
CALL_CHECKS = {
    "听得到吗", "能听到我吗", "能听见我吗", "你能听到我吗", "你能听见我吗",
    "能看到我的屏幕吗", "能看见我的屏幕吗", "能看到共享屏幕吗", "准备好了吗",
    "can you hear me", "can you see my screen", "is my microphone on", "are you ready", "how are you",
}


def looks_like_question(text: str, *, allow_follow_up: bool = False) -> bool:
    text = " ".join(text.split()).strip("，。,. ")
    if len(text) < 3 or text.casefold().rstrip("？?！!.。 ") in CALL_CHECKS:
        return False
    return bool(
        text.endswith(("?", "？", "吗", "嘛", "么", "好不好", "对不对"))
        or QUESTION_START.search(text)
        or QUESTION_WORDS.search(text)
        or ENGLISH_QUESTION.search(text)
        or INTERVIEW_INVITATION.search(text)
        or (allow_follow_up and FOLLOW_UP_QUESTION.fullmatch(text))
    )


def _tokens(text: str) -> list[str]:
    tokens = []
    for group in TOKEN_PATTERN.findall(text.casefold()):
        if "\u3400" <= group[0] <= "\u9fff":
            tokens.extend(group[index:index + 2] for index in range(len(group) - 1))
        else:
            tokens.append(group.rstrip("._-"))
    return [token for token in tokens if token and token not in COMMON_TERMS]


@dataclass(frozen=True)
class Evidence:
    source: str
    text: str


@dataclass(frozen=True)
class TranscriptLine:
    source: str
    text: str
    clock: str


@dataclass(frozen=True)
class MeetingSummary:
    text: str
    background: str


class KnowledgeBase:
    def __init__(self, excerpts: list[Evidence]):
        self.excerpts = excerpts
        self.lengths = []
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for index, excerpt in enumerate(excerpts):
            counts = Counter(_tokens(excerpt.text))
            self.lengths.append(sum(counts.values()))
            for token, count in counts.items():
                self.postings[token].append((index, count))
        self.average_length = sum(self.lengths) / len(excerpts) if excerpts else 0

    def search(self, query: str, count: int = 4) -> list[Evidence]:
        if not self.average_length:
            return []
        scores: dict[int, float] = defaultdict(float)
        for token in sorted(set(_tokens(query))):
            hits = self.postings.get(token, [])
            idf = math.log1p((len(self.excerpts) - len(hits) + 0.5) / (len(hits) + 0.5))
            for index, occurrences in hits:
                normalized = 0.25 + 0.75 * self.lengths[index] / self.average_length
                scores[index] += idf * occurrences * 2.5 / (occurrences + 1.5 * normalized)
        ordered = sorted(scores, key=lambda index: (-scores[index], index))
        return [self.excerpts[index] for index in ordered[:count]]


def _document_sections(path: Path):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        for number, page in enumerate(PdfReader(path).pages, 1):
            yield f" · 第 {number} 页", page.extract_text() or ""
    elif suffix == ".docx":
        from docx import Document

        document = Document(path)
        paragraphs = [paragraph.text for paragraph in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                paragraphs.append(" | ".join(cell.text for cell in row.cells))
        yield "", "\n".join(paragraphs)
    else:
        raw = path.read_bytes()
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            yield "", raw.decode("utf-16")
            return
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030", errors="replace")
        yield "", text


def load_knowledge(directory: Path) -> tuple[KnowledgeBase, int, list[str]]:
    excerpts = []
    documents = 0
    errors = []
    directory.mkdir(parents=True, exist_ok=True)
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in DOCUMENT_TYPES:
            continue
        name = path.relative_to(directory).as_posix()
        document_excerpts = []
        try:
            for page, raw in _document_sections(path):
                text = re.sub(r"\s+", " ", raw).strip()
                for start in range(0, len(text), 500):
                    document_excerpts.append(Evidence(name + page, text[start:start + 620].strip()))
                    if start + 620 >= len(text):
                        break
        except Exception as error:
            errors.append(f"{name}：{error}")
            continue
        if document_excerpts:
            excerpts.extend(document_excerpts)
            documents += 1
        else:
            errors.append(f"{name}：没有可提取的文字")
    return KnowledgeBase(excerpts), documents, errors


def load_meeting_materials(paths: Iterable[Path]) -> list[Evidence]:
    materials = []
    remaining = MAX_MEETING_MATERIAL_LENGTH
    for path in paths:
        if path.suffix.lower() not in DOCUMENT_TYPES:
            raise ValueError(f"不支持的会议资料格式 · {path.name}")
        first = len(materials)
        try:
            for location, raw in _document_sections(path):
                text = raw.strip()
                if not text:
                    continue
                if len(text) > remaining:
                    raise ValueError(f"会议资料文字合计最多 {MAX_MEETING_MATERIAL_LENGTH:,} 字，请选用相关节选")
                materials.append(Evidence(path.name + location, text))
                remaining -= len(text)
        except Exception as error:
            raise ValueError(f"读取「{path.name}」时出错 · {error}") from error
        if len(materials) == first:
            raise ValueError(f"「{path.name}」没有可提取的文字")
    return materials


def build_meeting_prompt(background: str, transcript: str, materials: Iterable[Evidence]) -> str:
    data = {
        "会议背景": background,
        "会议转写": transcript,
        "会议资料": [{"来源": item.source, "内容": item.text} for item in materials],
    }
    return "整理以下会议纪要。输入为 JSON。\n" + json.dumps(data, ensure_ascii=False)


def build_prompt(question: str, visible_transcript: str, *, automatic: bool = False, requirements: str = "",
                 recent_answers: Iterable[tuple[str, str]] = (), meeting: MeetingSummary | None = None) -> str:
    data = {
        "手动问题": question,
        "可见转写": visible_transcript,
    }
    if automatic:
        data["自动提问"] = True
    if requirements:
        data["回答要求"] = requirements
    if meeting is not None:
        data["会议上下文"] = {
            "会议背景": meeting.background,
            "会议总结": meeting.text,
        }
    history = []
    for earlier_question, answer in recent_answers:
        turn = {"问题": _limit_context(earlier_question, 400)} if earlier_question else {}
        turn["回答"] = _limit_context(answer, 700)
        history.append(turn)
    if history:
        data["最近问答"] = history
    return "请为以下面试题准备口述回答。输入为 JSON。\n" + json.dumps(data, ensure_ascii=False)


def _limit_context(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"
