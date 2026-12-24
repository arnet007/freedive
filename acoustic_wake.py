"""True acoustic wake-word detector using openWakeWord ONNX models (no Whisper, <1% CPU)."""

from __future__ import annotations

from collections import deque
from pathlib import Path
import threading
import time
from typing import Callable

import numpy as np

RATE = 16_000
FRAME_SAMPLES = 1280  # 80 ms per openWakeWord step
DEFAULT_THRESHOLD = 0.42
DEFAULT_MIC_GAIN = 3.0

WAKEWORD_DIR = Path.home() / ".freefall" / "models" / "wakeword"
MEL_MODEL = WAKEWORD_DIR / "melspectrogram.onnx"
EMB_MODEL = WAKEWORD_DIR / "embedding_model.onnx"
SILERO_VAD_MODEL = WAKEWORD_DIR / "silero_vad.onnx"

WAKE_MODELS: dict[str, tuple[str, str]] = {
    "hey_jarvis": ("hey_jarvis_v0.1.onnx", "Hey Jarvis"),
    "alexa": ("alexa_v0.1.onnx", "Alexa"),
    "hey_mycroft": ("hey_mycroft_v0.1.onnx", "Hey Mycroft"),
}


def acoustic_wake_available(model_key: str = "hey_jarvis") -> bool:
    if model_key == "nandi_grammar":
        from nandi_wake import nandi_grammar_available

        return nandi_grammar_available()
    info = WAKE_MODELS.get(model_key)
    if info is None:
        return False
    return MEL_MODEL.exists() and EMB_MODEL.exists() and (WAKEWORD_DIR / info[0]).exists()


def wake_label(model_key: str) -> str:
    if model_key == "nandi_grammar":
        return "Hey Nandi (Grammar)"
    info = WAKE_MODELS.get(model_key)
    return info[1] if info else model_key


class AcousticWakeDetector:
    """Streaming openWakeWord ONNX pipeline running on CPUExecutionProvider (safe beside CUDA Kokoro)."""

    def __init__(
        self,
        model_key: str = "hey_jarvis",
        *,
        threshold: float = DEFAULT_THRESHOLD,
        cooldown_s: float = 2.0,
    ) -> None:
        if model_key not in WAKE_MODELS:
            raise ValueError(f"Unknown acoustic wake model: {model_key}")
        self.model_key = model_key
        self.label = WAKE_MODELS[model_key][1]
        self.threshold = float(threshold)
        self.cooldown_s = float(cooldown_s)

        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3

        self._mel_sess = ort.InferenceSession(str(MEL_MODEL), sess_options=opts, providers=["CPUExecutionProvider"])
        self._emb_sess = ort.InferenceSession(str(EMB_MODEL), sess_options=opts, providers=["CPUExecutionProvider"])
        self._cls_sess = ort.InferenceSession(
            str(WAKEWORD_DIR / WAKE_MODELS[model_key][0]),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._mel_in = self._mel_sess.get_inputs()[0].name
        self._emb_in = self._emb_sess.get_inputs()[0].name
        self._cls_in = self._cls_sess.get_inputs()[0].name

        self.reset()

    def reset(self) -> None:
        self._raw_tail = np.zeros(480, dtype=np.float32)  # 3x160 sample context for streaming STFT
        self._pending = np.zeros(0, dtype=np.float32)
        self._mel_buf: deque[np.ndarray] = deque(maxlen=96)
        self._emb_buf: deque[np.ndarray] = deque(maxlen=16)
        self._cooldown_until = 0.0
        self._frames_seen = 0

    def _step_frame(self, frame_1280: np.ndarray) -> float:
        """Process exactly 1280 int16-scale float32 samples (80 ms); returns wake probability [0, 1]."""
        chunk = np.concatenate([self._raw_tail, frame_1280])[None, :].astype(np.float32)
        self._raw_tail = frame_1280[-480:].copy()

        mels = self._mel_sess.run(None, {self._mel_in: chunk})[0]
        mels = np.squeeze(mels).astype(np.float32)
        if mels.ndim == 1:
            mels = mels[None, :]
        # Exact openWakeWord normalization
        mels = (mels / 10.0) + 2.0
        for row in mels:
            self._mel_buf.append(row)

        if len(self._mel_buf) < 76:
            return 0.0

        mel_win = np.stack(list(self._mel_buf)[-76:], axis=0)[None, :, :, None]  # [1, 76, 32, 1]
        emb = self._emb_sess.run(None, {self._emb_in: mel_win})[0]
        emb_vec = np.asarray(emb, dtype=np.float32).reshape(96)
        self._emb_buf.append(emb_vec)

        if len(self._emb_buf) < 16:
            return 0.0

        self._frames_seen += 1
        emb_win = np.stack(list(self._emb_buf), axis=0)[None, :, :]  # [1, 16, 96]
        score = float(self._cls_sess.run(None, {self._cls_in: emb_win})[0].reshape(-1)[0])
        return score

    def process_pcm16(self, pcm: bytes, sample_rate: int = RATE) -> tuple[bool, float]:
        """Feed arbitrary PCM16 mono bytes. Returns (triggered, peak_score)."""
        if not pcm:
            return False, 0.0
        raw = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
        if raw.size == 0:
            return False, 0.0
        if sample_rate != RATE and sample_rate > 0:
            at = np.arange(int(raw.size * RATE / sample_rate)) * (sample_rate / RATE)
            raw = np.interp(at, np.arange(raw.size), raw).astype(np.float32)

        self._pending = np.concatenate([self._pending, raw])
        best = 0.0
        triggered = False
        now = time.monotonic()

        while self._pending.size >= FRAME_SAMPLES:
            frame = self._pending[:FRAME_SAMPLES]
            self._pending = self._pending[FRAME_SAMPLES:]
            score = self._step_frame(frame)
            if score > best:
                best = score
            if score >= self.threshold and now >= self._cooldown_until:
                self._cooldown_until = now + self.cooldown_s
                triggered = True
        return triggered, best


def wait_for_wake_word(
    model_key: str,
    *,
    stop_event: threading.Event,
    threshold: float = DEFAULT_THRESHOLD,
    gain: float = DEFAULT_MIC_GAIN,
    on_detect: Callable[[float], None] | None = None,
    on_debug: Callable[[str], None] | None = None,
    device: int | None = None,
) -> float | None:
    """Block listening on default mic using openWakeWord ONNX until wake word fires or stop_event is set.

    Applies peak-safe quiet-mic gain (default 3.0x, soft-capped at 0.92 peak) so built-in laptop mics
    reach openWakeWord's expected loudness without clipping louder speech.
    Returns the peak detection score on trigger, or None if cancelled.
    """
    import sounddevice as sd

    det = AcousticWakeDetector(model_key, threshold=threshold)
    hit_score: list[float] = []
    hit_ev = threading.Event()
    last_dbg = [0.0]
    err_logged = [False]
    safe_gain = max(1.0, min(8.0, float(gain)))

    try:
        dev_info = sd.query_devices(device=device, kind="input")
        if on_debug is not None:
            on_debug(f'Wake mic: {dev_info["name"]} (thr={threshold:.2f}, gain={safe_gain:.1f}x)')
    except Exception as exc:
        if on_debug is not None:
            on_debug(f"Wake mic query failed: {exc}")

    def _callback(indata, frames, time_info, status):  # noqa: ARG001
        if stop_event.is_set() or hit_ev.is_set():
            return
        try:
            sig = np.asarray(indata[:, 0], dtype=np.float32)
            peak = float(np.max(np.abs(sig))) if sig.size else 0.0
            eff_gain = min(safe_gain, 0.92 / peak) if peak > 1e-4 else 1.0
            boosted = np.clip(sig * eff_gain, -1.0, 1.0)
            pcm = (boosted * 32767.0).astype(np.int16).tobytes()
            fired, score = det.process_pcm16(pcm, RATE)
            if fired:
                hit_score.append(score)
                hit_ev.set()
            elif on_debug is not None and score >= 0.15:
                now = time.monotonic()
                if now - last_dbg[0] >= 2.0:
                    last_dbg[0] = now
                    on_debug(f"Wake near-miss {det.label}: score={score:.2f} (need {threshold:.2f})")
        except Exception as exc:
            if on_debug is not None and not err_logged[0]:
                err_logged[0] = True
                on_debug(f"Wake callback error: {type(exc).__name__}: {exc}")

    with sd.InputStream(
        samplerate=RATE,
        channels=1,
        dtype="float32",
        blocksize=FRAME_SAMPLES,
        device=device,
        callback=_callback,
    ):
        while not stop_event.is_set() and not hit_ev.is_set():
            hit_ev.wait(0.1)

    if hit_score:
        sc = hit_score[0]
        if on_detect is not None:
            on_detect(sc)
        return sc
    return None
