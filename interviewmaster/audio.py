"""Windows WASAPI capture and local streaming speech recognition."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

import numpy as np

from .models import find_model


@dataclass(frozen=True)
class AudioDevice:
    index: int
    name: str
    kind: str
    rate: int
    channels: int
    default: bool = False

    @property
    def label(self) -> str:
        return f"{self.kind} · {self.name}" + ("（默认）" if self.default else "")


def _device(info: dict, kind: str, default_index: int) -> AudioDevice:
    name = info["name"].removesuffix(" [Loopback]")
    return AudioDevice(info["index"], name, kind, int(info["defaultSampleRate"]),
                       info["maxInputChannels"], info["index"] == default_index)


def list_audio_devices() -> list[AudioDevice]:
    import pyaudiowpatch as pa

    audio = pa.PyAudio()
    try:
        host = audio.get_host_api_info_by_type(pa.paWASAPI)
        try:
            default_output = audio.get_default_wasapi_loopback()["index"]
        except (OSError, ValueError, LookupError):
            default_output = -1
        devices = [
            _device(info, "系统音频", default_output)
            for info in audio.get_loopback_device_info_generator()
        ]
        devices.extend(
            _device(info, "麦克风", host["defaultInputDevice"])
            for info in audio.get_device_info_generator_by_host_api(host_api_index=host["index"])
            if info["maxInputChannels"] and not info["isLoopbackDevice"]
        )
        return sorted(devices, key=lambda device: (device.kind != "系统音频", not device.default, device.index))
    finally:
        audio.terminate()


class SpeechRecognizer:
    def __init__(self, directory: Path | None = None):
        self.directory = directory
        self.model_name = ""
        self._recognizer = None

    def open_stream(self, sample_rate: int):
        if self._recognizer is None:
            model = find_model(self.directory)
            if model is None:
                raise RuntimeError("缺少完整的中英转写模型。请先运行 setup.bat。")
            import sherpa_onnx

            self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                num_threads=2, provider="cpu", decoding_method="greedy_search", enable_endpoint_detection=True,
                rule2_min_trailing_silence=0.9, rule3_min_utterance_length=25,
                **model.recognizer_paths(),
            )
            self.model_name = model.name
        return RecognitionStream(self._recognizer, sample_rate)


class RecognitionStream:
    def __init__(self, recognizer, sample_rate: int):
        self._recognizer = recognizer
        self._stream = recognizer.create_stream()
        self._sample_rate = sample_rate
        self._last = ""

    def feed(self, samples: np.ndarray) -> tuple[str, str] | None:
        self._stream.accept_waveform(self._sample_rate, samples)
        text = self._decode()
        if self._recognizer.is_endpoint(self._stream):
            self._recognizer.reset(self._stream)
            self._last = ""
            return ("final", text) if text else ("partial", "")
        if text != self._last:
            self._last = text
            return "partial", text
        return None

    def finish(self) -> str:
        # Supply the right context needed to decode the last incomplete encoder chunk.
        self._stream.accept_waveform(self._sample_rate, np.zeros(self._sample_rate, dtype=np.float32))
        self._stream.input_finished()
        return self._decode()

    def _decode(self) -> str:
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)
        return self._recognizer.get_result(self._stream).strip()


def pcm_to_mono(raw: bytes, channels: int) -> np.ndarray:
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples / 32768.0


class AudioCapture(Thread):
    def __init__(self, device: AudioDevice, recognizer: SpeechRecognizer,
                 publish: Callable[[str, str], None]):
        super().__init__(name="InterviewMaster audio", daemon=True)
        self.device = device
        self.recognizer = recognizer
        self.publish = publish
        self._stopping = Event()
        self._finish_on_stop = False

    def stop(self, *, finalize: bool = False) -> None:
        self._finish_on_stop = finalize
        self._stopping.set()

    def run(self) -> None:
        audio = None
        stream = None
        try:
            import pyaudiowpatch as pa

            device = self.device
            if self._stopping.is_set():
                return
            audio = pa.PyAudio()
            frames = max(1, device.rate // 10)
            live_buffer_limit = 10
            buffer_limit = 60  # Keep opening words while the model loads on the first capture.
            frames_queue = Queue(maxsize=buffer_limit)
            silence = np.zeros(frames, dtype=np.float32)

            def enqueue(data, _frames, _time_info, _flags):
                if self._stopping.is_set():
                    return None, pa.paComplete
                if frames_queue.qsize() >= buffer_limit:
                    # Prefer live audio when the decoder temporarily falls behind.
                    try:
                        frames_queue.get_nowait()
                    except Empty:
                        pass
                frames_queue.put_nowait(data)
                return None, pa.paContinue

            stream = audio.open(
                format=pa.paInt16, channels=device.channels, rate=device.rate,
                input=True, input_device_index=device.index, frames_per_buffer=frames,
                stream_callback=enqueue, start=False,
            )
            if self._stopping.is_set():
                return
            stream.start_stream()
            if self._stopping.is_set() and not self._finish_on_stop:
                return
            model_name = self.recognizer.model_name
            self.publish("started", f"{device.label} · {model_name or '正在载入转写模型'}")
            decoder = self.recognizer.open_stream(device.rate)
            if not model_name and not self._stopping.is_set():
                self.publish("started", f"{device.label} · {self.recognizer.model_name}")
            silence_frames_left = 0
            while not self._stopping.is_set():
                try:
                    raw = frames_queue.get(timeout=0.1)
                    samples = pcm_to_mono(raw, device.channels)
                    silence_frames_left = 18
                except Empty:
                    if self._stopping.is_set():
                        break
                    if not stream.is_active():
                        raise RuntimeError("音频设备已断开，请刷新并重新选择。")
                    if not silence_frames_left:
                        continue
                    # Some loopback devices stop invoking the callback during silence.
                    samples = silence
                    silence_frames_left -= 1
                if self._stopping.is_set() and not self._finish_on_stop:
                    break
                event = decoder.feed(samples)
                if buffer_limit > live_buffer_limit and frames_queue.qsize() < live_buffer_limit:
                    buffer_limit = live_buffer_limit
                if event is not None and (not self._stopping.is_set() or self._finish_on_stop):
                    self.publish(*event)
            if self._finish_on_stop:
                stream.close()
                stream = None
                while True:
                    try:
                        raw = frames_queue.get_nowait()
                    except Empty:
                        break
                    event = decoder.feed(pcm_to_mono(raw, device.channels))
                    if event is not None and event[0] == "final":
                        self.publish(*event)
                text = decoder.finish()
                if text:
                    self.publish("final", text)
        except Exception as error:
            if not self._stopping.is_set():
                self.publish("error", str(error))
        finally:
            try:
                if stream is not None:
                    stream.close()
            finally:
                try:
                    if audio is not None:
                        audio.terminate()
                finally:
                    self.publish("stopped", "")
