"""Store reusable answer preferences for the Windows user."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory


ANSWER_SETTINGS_PATH = (
    Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    / "InterviewMaster" / "answer-settings.json"
)
MAX_REQUIREMENTS_LENGTH = 2_000


@dataclass(frozen=True)
class AnswerSettings:
    requirements: str = ""
    continue_context: bool = True

    @classmethod
    def load(cls, path: Path) -> "AnswerSettings":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        requirements = data.get("requirements")
        return cls(
            requirements.strip()[:MAX_REQUIREMENTS_LENGTH] if isinstance(requirements, str) else "",
            data.get("continue_context") is not False,
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"requirements": self.requirements, "continue_context": self.continue_context}
        with TemporaryDirectory(dir=path.parent) as directory:
            temporary = Path(directory) / path.name
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
