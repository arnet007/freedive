"""Local speaker verification (Voice ID) via WeSpeaker ResNet34 ONNX + pure-numpy 80-bin Fbank."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np

RATE = 16_000
DEFAULT_THRESHOLD = 0.55

VOICE_ID_MODEL_PATH = Path.home() / ".freefall" / "models" / "voice_id" / "voxceleb_resnet34_LM.onnx"
VOICEPRINT_PATH = Path.home() / ".freefall" / "voiceprint.npy"

ENROLL_PHRASES: tuple[str, ...] = (
    "Hey Nandi, what is the weather today?",
    "Open my browser and check my downloads folder.",
    "Remember that this is my personal computer.",
)


def voice_id_available() -> bool:
    return VOICE_ID_MODEL_PATH.exists()


def has_voiceprint() -> bool:
    return VOICEPRINT_PATH.exists()


def forget_voice() -> bool:
    if VOICEPRINT_PATH.exists():
        try:
            VOICEPRINT_PATH.unlink()
            return True
        except OSError:
            return False
    return False


def _hz_to_mel(hz: np.ndarray) -> np.ndarray:
    return 1127.0 * np.log1p(hz / 700.0)


def _mel_to_hz(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (np.exp(mel / 1127.0) - 1.0)


def _mel_filterbank(n_fft: int = 512, n_mels: int = 80, sr: int = RATE, fmin: float = 20.0, fmax: float = 7600.0) -> np.ndarray:
    bins = n_fft // 2 + 1
    fft_freqs = np.linspace(0.0, sr / 2.0, bins, dtype=np.float32)
    mels = np.linspace(_hz_to_mel(np.array(fmin)), _hz_to_mel(np.array(fmax)), n_mels + 2)
    hz_pts = _mel_to_hz(mels).astype(np.float32)

    fb = np.zeros((n_mels, bins), dtype=np.float32)
    for m in range(n_mels):
        left, center, right = hz_pts[m], hz_pts[m + 1], hz_pts[m + 2]
        if center > left:
            up = (fft_freqs - left) / (center - left)
            fb[m] = np.maximum(fb[m], np.where((fft_freqs >= left) & (fft_freqs <= center), up, 0.0))
        if right > center:
            down = (right - fft_freqs) / (right - center)
            fb[m] = np.maximum(fb[m], np.where((fft_freqs > center) & (fft_freqs <= right), down, 0.0))
    return fb


_FBANK_MAT = _mel_filterbank(512, 80, RATE)
_WIN_400 = (0.5 - 0.5 * np.cos(np.linspace(0, 2 * np.pi, 400, endpoint=False, dtype=np.float32))) ** 0.85  # Povey


def compute_fbank80(samples: np.ndarray) -> np.ndarray:
    """Compute Kaldi-style 80-bin log-mel filterbank [T, 80] with CMN mean subtraction."""
    wav = np.asarray(samples, dtype=np.float32).reshape(-1)
    if wav.size < 480:
        wav = np.pad(wav, (0, 480 - wav.size))
    # Peak-safe scale to int16-like dynamic range (Kaldi expectation) without distorting silence
    if np.max(np.abs(wav)) <= 1.5:
        wav = wav * 32768.0
    # DC offset removal + pre-emphasis
    wav = wav - np.mean(wav)
    pre = np.empty_like(wav)
    pre[0] = wav[0]
    pre[1:] = wav[1:] - 0.97 * wav[:-1]

    frame_len, hop, n_fft = 400, 160, 512
    n_frames = 1 + (len(pre) - frame_len) // hop
    if n_frames <= 0:
        return np.zeros((1, 80), dtype=np.float32)

    idx = np.arange(frame_len)[None, :] + (np.arange(n_frames) * hop)[:, None]
    frames = pre[idx] * _WIN_400[None, :]
    spec = np.fft.rfft(frames, n=n_fft, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    mel = np.matmul(power, _FBANK_MAT.T)
    log_mel = np.log(np.maximum(mel, 1e-10)).astype(np.float32)
    # Cepstral mean normalization (CMN) required by WeSpeaker ResNet34
    log_mel -= np.mean(log_mel, axis=0, keepdims=True)
    return log_mel


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


class VoiceID:
    """Thread-safe local speaker verifier backed by WeSpeaker ResNet34 ONNX."""

    def __init__(self, *, threshold: float = DEFAULT_THRESHOLD) -> None:
        self.threshold = float(threshold)
        self._lock = threading.Lock()
        self._sess = None
        self._voiceprint: np.ndarray | None = None
        self._vp_mtime = 0.0
        self._load_voiceprint()

    def _ensure_session(self):
        if self._sess is not None:
            return self._sess
        if not voice_id_available():
            raise FileNotFoundError(f"Voice ID model missing: {VOICE_ID_MODEL_PATH}")
        import onnxruntime as ort

        self._sess = ort.InferenceSession(str(VOICE_ID_MODEL_PATH), providers=["CPUExecutionProvider"])
        return self._sess

    def _load_voiceprint(self) -> np.ndarray | None:
        if not VOICEPRINT_PATH.exists():
            self._voiceprint = None
            self._vp_mtime = 0.0
            return None
        try:
            mt = VOICEPRINT_PATH.stat().st_mtime
            if self._voiceprint is None or mt != self._vp_mtime:
                emb = np.load(str(VOICEPRINT_PATH)).astype(np.float32).reshape(-1)
                n = np.linalg.norm(emb)
                if n > 1e-8:
                    emb = emb / n
                self._voiceprint = emb
                self._vp_mtime = mt
        except Exception:
            self._voiceprint = None
        return self._voiceprint

    def extract_embedding(self, samples_16k: np.ndarray) -> np.ndarray:
        feats = compute_fbank80(samples_16k)[None, :, :]  # [1, T, 80]
        with self._lock:
            sess = self._ensure_session()
            out = sess.run(["embs"], {"feats": feats})[0]
        emb = np.asarray(out[0], dtype=np.float32)
        n = float(np.linalg.norm(emb))
        return emb / n if n > 1e-8 else emb

    def verify(self, samples_16k: np.ndarray) -> tuple[bool, float]:
        """Return (is_owner, cosine_score). Always returns (True, 1.0) if not enrolled yet."""
        vp = self._load_voiceprint()
        if vp is None:
            return True, 1.0
        wav = np.asarray(samples_16k, dtype=np.float32).reshape(-1)
        if wav.size < RATE * 0.45:  # too short for reliable embedding
            return True, 1.0
        emb = self.extract_embedding(wav)
        score = cosine_similarity(emb, vp)
        return score >= self.threshold, score

    def enroll_clips(self, clips: list[np.ndarray]) -> Path:
        embs = [self.extract_embedding(c) for c in clips if np.asarray(c).size >= RATE * 0.5]
        if not embs:
            raise ValueError("No valid audio clips recorded for Voice ID enrollment.")
        avg = np.mean(np.stack(embs, axis=0), axis=0).astype(np.float32)
        n = float(np.linalg.norm(avg))
        if n > 1e-8:
            avg = avg / n
        VOICEPRINT_PATH.parent.mkdir(parents=True, exist_ok=True)
        np.save(str(VOICEPRINT_PATH), avg)
        self._voiceprint = avg
        self._vp_mtime = VOICEPRINT_PATH.stat().st_mtime
        return VOICEPRINT_PATH

    def enroll_from_mic(
        self,
        *,
        on_prompt: Callable[[str], None] | None = None,
        clip_seconds: float = 3.2,
    ) -> Path:
        """Record 3 short spoken phrases from the default mic and save local voiceprint."""
        import sounddevice as sd

        clips: list[np.ndarray] = []
        for idx, phrase in enumerate(ENROLL_PHRASES, start=1):
            if on_prompt is not None:
                on_prompt(f"Voice ID {idx}/3 — say: \"{phrase}\"")
            time.sleep(0.45)
            rec = sd.rec(int(clip_seconds * RATE), samplerate=RATE, channels=1, dtype="float32")
            sd.wait()
            clips.append(rec.reshape(-1))
        return self.enroll_clips(clips)
