"""Select and install the pinned bilingual streaming ASR model."""

from dataclasses import dataclass, replace
import hashlib
import os
from pathlib import Path
from shutil import copyfileobj
import tarfile
import tempfile
from urllib.request import Request, urlopen

PROJECT_DIR = Path(__file__).resolve().parents[1]
MODEL_DIR = PROJECT_DIR / "models" / "x-asr-zh-en-480ms"
KNOWLEDGE_DIR = PROJECT_DIR / "资料"
MODEL_RELEASE = "sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05"
MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{MODEL_RELEASE}.tar.bz2"
ARCHIVE_SIZE = 133895136
ARCHIVE_SHA256 = "fa5f63d618e5a01526e275a358bb7772e403f84808a4769fba52cffd8160bf74"


@dataclass(frozen=True)
class StreamingModel:
    name: str
    directory: Path
    files: dict[str, tuple[str, int, str]]

    def is_installed(self, *, verify: bool = False) -> bool:
        for filename, size, digest in self.files.values():
            path = self.directory / filename
            if not path.is_file() or path.stat().st_size != size:
                return False
            if verify and _sha256(path) != digest:
                return False
        return True

    def recognizer_paths(self) -> dict[str, str]:
        return {option: str(self.directory / filename) for option, (filename, _, _) in self.files.items()}


X_ASR = StreamingModel("X-ASR", MODEL_DIR, {
    "encoder": ("encoder.int8.onnx", 155278641,
                "908596dcc137a73b95be908ca55e88caa1b3dbbe8027c171615f4b0609c5eb1e"),
    "decoder": ("decoder.onnx", 11309084,
                "a1cbc9eac2d5e3fb6617a218c67ad6daaa7f4e0fd225f08b2c22ab0413c8c257"),
    "joiner": ("joiner.int8.onnx", 2581422,
               "aedb7fa697b2ab43f20499826fff7c997eea7d67db77be97769aeeeb726e63b3"),
    "tokens": ("tokens.txt", 58806,
               "b818a60878b9aae978cbb8ad594acbd403d76d1af2e31ef4197c84e2dbdba27c"),
})
ZIPFORMER = StreamingModel("Zipformer", PROJECT_DIR / "models" / "zipformer-zh-en", {
    "encoder": ("encoder-epoch-99-avg-1.int8.onnx", 181895032,
                "8fa764187a261844f859d7143ebaa563af5d10adfece4c18a8f414c88cba2a9b"),
    "decoder": ("decoder-epoch-99-avg-1.onnx", 13876452,
                "2e3b5ec371f8899ee6acd829fd753ba45772df57a91bdf37cde3136354e7db7d"),
    "joiner": ("joiner-epoch-99-avg-1.int8.onnx", 3228404,
               "1ed689c5ed19dbaa725d9d191bb4822b5f4855a39e1ffd28cbc1f340d25b2ee0"),
    "tokens": ("tokens.txt", 56317,
               "a8e0e4ec53810e433789b54a5c0134a7eaa2ffca595a6334d54c00da858841d3"),
})


def find_model(directory: Path | None = None) -> StreamingModel | None:
    for installed in (X_ASR, ZIPFORMER):
        model = installed if directory is None else replace(installed, directory=directory)
        if model.is_installed():
            return model
    return None


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def install_model(directory: Path = MODEL_DIR) -> None:
    model = replace(X_ASR, directory=directory)
    if model.is_installed(verify=True):
        print(f"已验证 {model.name} 本地转写模型", flush=True)
        return

    print(f"正在下载 {model.name} 本地转写模型（{ARCHIVE_SIZE / 1024**2:.0f} MiB）", flush=True)
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory.parent, prefix=".x-asr-") as work:
        staging = Path(work)
        archive = staging / "model.tar.bz2"
        request = Request(MODEL_URL, headers={"User-Agent": "InterviewMaster/0.1.0"})
        with urlopen(request, timeout=45) as response, archive.open("wb") as target:
            downloaded = 0
            while block := response.read(1024 * 1024):
                downloaded += len(block)
                if downloaded > ARCHIVE_SIZE:
                    raise ValueError("转写模型压缩包大小异常")
                target.write(block)
        if downloaded != ARCHIVE_SIZE or _sha256(archive) != ARCHIVE_SHA256:
            raise ValueError("转写模型压缩包的完整性校验失败")

        expected_members = {
            f"{MODEL_RELEASE}/{filename}": (filename, size) for filename, size, _ in model.files.values()
        }
        with tarfile.open(archive, "r|bz2") as bundle:
            for member in bundle:
                if member.name not in expected_members:
                    continue
                filename, size = expected_members[member.name]
                if not member.isfile() or member.size != size:
                    raise ValueError(f"模型文件 {filename} 大小或类型异常")
                with bundle.extractfile(member) as source, (staging / filename).open("wb") as target:
                    copyfileobj(source, target)

        if not replace(model, directory=staging).is_installed(verify=True):
            raise ValueError("转写模型文件的完整性校验失败")
        directory.mkdir(parents=True, exist_ok=True)
        for filename, _, _ in model.files.values():
            os.replace(staging / filename, directory / filename)
        print(f"已安装 {model.name} 本地转写模型", flush=True)
