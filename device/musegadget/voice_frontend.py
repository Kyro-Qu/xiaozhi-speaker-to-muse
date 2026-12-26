#!/usr/bin/env python3
"""RK3308 voice front-end for Muse voice mode (Phase 2/3).

Pure-stdlib (ctypes) bindings to the sherpa-onnx C API already present on the
stock rootfs (/usr/lib/libsherpa-onnx-c-api.so, v2.0.1 ABI):
  * SherpaKws  : streaming keyword spotter with custom pinyin keywords
                 (e.g. "n ǐ h ǎo j iǎ w éi s ī @你好贾维斯"), reusing the stock
                 /usr/share/xiaozhi/models/kws Zipformer transducer model.
  * SileroVad  : Silero VAD via SherpaOnnxVoiceActivityDetector
                 (/usr/share/xiaozhi/models/silero_vad.onnx).
  * Agc        : lightweight per-frame software AGC (boost-only, noise-gated).
  * mix_channels(): multi-mic mixing helpers (avg4 / weighted / best channel).

The struct layouts below follow the sherpa-onnx v2.0.1 c-api.h.
"""
from __future__ import annotations

import array
import ctypes
import math
import os
import threading
from ctypes import (POINTER, Structure, byref, c_char_p, c_float, c_int32,
                    c_int64, c_void_p)

SHERPA_LIB = "/usr/lib/libsherpa-onnx-c-api.so"
KWS_DIR = "/usr/share/xiaozhi/models/kws"
SILERO_MODEL = "/usr/share/xiaozhi/models/silero_vad.onnx"

# ----------------------------------------------------------------------------
# ctypes definitions (sherpa-onnx v2.0.1)
# ----------------------------------------------------------------------------
class OnlineTransducerConfig(Structure):
    _fields_ = [("encoder", c_char_p), ("decoder", c_char_p), ("joiner", c_char_p)]


class OnlineParaformerConfig(Structure):
    _fields_ = [("encoder", c_char_p), ("decoder", c_char_p)]


class OnlineZipformer2CtcConfig(Structure):
    _fields_ = [("model", c_char_p)]


class OnlineNemoCtcConfig(Structure):
    _fields_ = [("model", c_char_p)]


class OnlineToneCtcConfig(Structure):
    _fields_ = [("model", c_char_p)]


class OnlineModelConfig(Structure):
    _fields_ = [
        ("transducer", OnlineTransducerConfig),
        ("paraformer", OnlineParaformerConfig),
        ("zipformer2_ctc", OnlineZipformer2CtcConfig),
        ("tokens", c_char_p),
        ("num_threads", c_int32),
        ("provider", c_char_p),
        ("debug", c_int32),
        ("model_type", c_char_p),
        ("modeling_unit", c_char_p),
        ("bpe_vocab", c_char_p),
        ("tokens_buf", c_char_p),
        ("tokens_buf_size", c_int32),
        ("nemo_ctc", OnlineNemoCtcConfig),
        ("t_one_ctc", OnlineToneCtcConfig),
    ]


class FeatureConfig(Structure):
    _fields_ = [("sample_rate", c_int32), ("feature_dim", c_int32)]


class KeywordSpotterConfig(Structure):
    _fields_ = [
        ("feat_config", FeatureConfig),
        ("model_config", OnlineModelConfig),
        ("max_active_paths", c_int32),
        ("num_trailing_blanks", c_int32),
        ("keywords_score", c_float),
        ("keywords_threshold", c_float),
        ("keywords_file", c_char_p),
        ("keywords_buf", c_char_p),
        ("keywords_buf_size", c_int32),
    ]


class KeywordResult(Structure):
    _fields_ = [
        ("keyword", c_char_p),
        ("tokens", c_char_p),
        ("tokens_arr", POINTER(c_char_p)),
        ("count", c_int32),
        ("timestamps", POINTER(c_float)),
        ("start_time", c_float),
        ("json", c_char_p),
    ]


class SileroVadModelConfig(Structure):
    _fields_ = [
        ("model", c_char_p),
        ("threshold", c_float),
        ("min_silence_duration", c_float),
        ("min_speech_duration", c_float),
        ("window_size", c_int32),
        ("max_speech_duration", c_float),
    ]


class TenVadModelConfig(Structure):
    _fields_ = [
        ("model", c_char_p),
        ("threshold", c_float),
        ("min_silence_duration", c_float),
        ("min_speech_duration", c_float),
        ("window_size", c_int32),
        ("max_speech_duration", c_float),
    ]


class VadModelConfig(Structure):
    _fields_ = [
        ("silero_vad", SileroVadModelConfig),
        ("sample_rate", c_int32),
        ("num_threads", c_int32),
        ("provider", c_char_p),
        ("debug", c_int32),
        ("ten_vad", TenVadModelConfig),
    ]


class SpeechSegment(Structure):
    _fields_ = [("start", c_int64), ("samples", POINTER(c_float)), ("n", c_int32)]


_LIB = None
_LIB_LOCK = threading.Lock()


def _load_lib():
    global _LIB
    with _LIB_LOCK:
        if _LIB is not None:
            return _LIB
        lib = ctypes.CDLL(SHERPA_LIB)
        lib.SherpaOnnxCreateKeywordSpotter.argtypes = [POINTER(KeywordSpotterConfig)]
        lib.SherpaOnnxCreateKeywordSpotter.restype = c_void_p
        lib.SherpaOnnxDestroyKeywordSpotter.argtypes = [c_void_p]
        lib.SherpaOnnxCreateKeywordStream.argtypes = [c_void_p]
        lib.SherpaOnnxCreateKeywordStream.restype = c_void_p
        lib.SherpaOnnxCreateKeywordStreamWithKeywords.argtypes = [c_void_p, c_char_p]
        lib.SherpaOnnxCreateKeywordStreamWithKeywords.restype = c_void_p
        lib.SherpaOnnxIsKeywordStreamReady.argtypes = [c_void_p, c_void_p]
        lib.SherpaOnnxIsKeywordStreamReady.restype = c_int32
        lib.SherpaOnnxDecodeKeywordStream.argtypes = [c_void_p, c_void_p]
        lib.SherpaOnnxResetKeywordStream.argtypes = [c_void_p, c_void_p]
        lib.SherpaOnnxGetKeywordResult.argtypes = [c_void_p, c_void_p]
        lib.SherpaOnnxGetKeywordResult.restype = POINTER(KeywordResult)
        lib.SherpaOnnxDestroyKeywordResult.argtypes = [POINTER(KeywordResult)]
        lib.SherpaOnnxOnlineStreamAcceptWaveform.argtypes = [c_void_p, c_int32, POINTER(c_float), c_int32]
        lib.SherpaOnnxDestroyOnlineStream.argtypes = [c_void_p]
        lib.SherpaOnnxCreateVoiceActivityDetector.argtypes = [POINTER(VadModelConfig), c_float]
        lib.SherpaOnnxCreateVoiceActivityDetector.restype = c_void_p
        lib.SherpaOnnxDestroyVoiceActivityDetector.argtypes = [c_void_p]
        lib.SherpaOnnxVoiceActivityDetectorAcceptWaveform.argtypes = [c_void_p, POINTER(c_float), c_int32]
        lib.SherpaOnnxVoiceActivityDetectorEmpty.argtypes = [c_void_p]
        lib.SherpaOnnxVoiceActivityDetectorEmpty.restype = c_int32
        lib.SherpaOnnxVoiceActivityDetectorDetected.argtypes = [c_void_p]
        lib.SherpaOnnxVoiceActivityDetectorDetected.restype = c_int32
        lib.SherpaOnnxVoiceActivityDetectorFront.argtypes = [c_void_p]
        lib.SherpaOnnxVoiceActivityDetectorFront.restype = POINTER(SpeechSegment)
        lib.SherpaOnnxDestroySpeechSegment.argtypes = [POINTER(SpeechSegment)]
        lib.SherpaOnnxVoiceActivityDetectorPop.argtypes = [c_void_p]
        lib.SherpaOnnxVoiceActivityDetectorReset.argtypes = [c_void_p]
        lib.SherpaOnnxVoiceActivityDetectorFlush.argtypes = [c_void_p]
        _LIB = lib
        return lib


def _to_float_buf(pcm_bytes: bytes):
    """int16 LE bytes -> ctypes float array in [-1, 1]."""
    n = len(pcm_bytes) // 2
    a = array.array("h")
    a.frombytes(pcm_bytes[: n * 2])
    if os.sys.byteorder != "little":
        a.byteswap()
    buf = (c_float * n)()
    inv = 1.0 / 32768.0
    for i, v in enumerate(a):
        buf[i] = v * inv
    return buf, n


# ----------------------------------------------------------------------------
# Keyword spotter
# ----------------------------------------------------------------------------
DEFAULT_KEYWORDS = "n ǐ h ǎo j iǎ w éi s ī @你好贾维斯"


class SherpaKws:
    """Streaming keyword spotter fed with 16 kHz mono int16 PCM (feed() chunks of any size)."""

    def __init__(self, keywords: str = DEFAULT_KEYWORDS, *, threshold: float = 0.25, score: float = 3.0,
                 num_threads: int = 1, max_active_paths: int = 4, num_trailing_blanks: int = 1,
                 kws_dir: str = KWS_DIR, lib: str | None = None, debug: bool = False):
        self._lib = ctypes.CDLL(lib) if lib else _load_lib()
        if lib:
            # apply the same argtypes when loading an alternate library path
            pass
        self._closed = False
        self._lock = threading.Lock()
        self._pending = b""
        self.last_keyword = ""
        self.last_start_time = 0.0

        cfg = KeywordSpotterConfig()
        ctypes.memset(byref(cfg), 0, ctypes.sizeof(cfg))
        cfg.feat_config.sample_rate = 16000
        cfg.feat_config.feature_dim = 80
        cfg.model_config.transducer.encoder = os.path.join(kws_dir, "encoder.onnx").encode()
        cfg.model_config.transducer.decoder = os.path.join(kws_dir, "decoder.onnx").encode()
        cfg.model_config.transducer.joiner = os.path.join(kws_dir, "joiner.onnx").encode()
        cfg.model_config.tokens = os.path.join(kws_dir, "tokens.txt").encode()
        cfg.model_config.num_threads = num_threads
        cfg.model_config.provider = b"cpu"
        cfg.model_config.debug = 1 if debug else 0
        cfg.max_active_paths = max_active_paths
        cfg.num_trailing_blanks = num_trailing_blanks
        cfg.keywords_score = float(score)
        cfg.keywords_threshold = float(threshold)
        self._kw_bytes = keywords.strip().encode("utf-8")
        cfg.keywords_buf = self._kw_bytes
        cfg.keywords_buf_size = len(self._kw_bytes)
        self._cfg = cfg  # keep alive
        spotter = self._lib.SherpaOnnxCreateKeywordSpotter(byref(cfg))
        if not spotter:
            raise RuntimeError("SherpaOnnxCreateKeywordSpotter failed")
        self._spotter = spotter
        stream = self._lib.SherpaOnnxCreateKeywordStream(spotter)
        if not stream:
            self._lib.SherpaOnnxDestroyKeywordSpotter(spotter)
            raise RuntimeError("SherpaOnnxCreateKeywordStream failed")
        self._stream = stream

    def feed(self, pcm_bytes: bytes) -> bool:
        """Feed int16 LE mono 16k PCM; returns True if the keyword fired."""
        with self._lock:
            if self._closed:
                raise RuntimeError("SherpaKws is closed")
            data = self._pending + pcm_bytes
            usable = len(data) & ~1
            self._pending = data[usable:]
            if usable == 0:
                return False
            buf, n = _to_float_buf(data[:usable])
            lib = self._lib
            lib.SherpaOnnxOnlineStreamAcceptWaveform(self._stream, 16000, buf, n)
            fired = False
            while lib.SherpaOnnxIsKeywordStreamReady(self._spotter, self._stream):
                lib.SherpaOnnxDecodeKeywordStream(self._spotter, self._stream)
                res = lib.SherpaOnnxGetKeywordResult(self._spotter, self._stream)
                if res:
                    kw = res.contents.keyword
                    if kw:
                        self.last_keyword = kw.decode("utf-8", "replace")
                        self.last_start_time = float(res.contents.start_time)
                        fired = True
                        lib.SherpaOnnxDestroyKeywordResult(res)
                        lib.SherpaOnnxResetKeywordStream(self._spotter, self._stream)
                        break
                    lib.SherpaOnnxDestroyKeywordResult(res)
            return fired

    def reset(self) -> None:
        with self._lock:
            if not self._closed:
                self._lib.SherpaOnnxResetKeywordStream(self._spotter, self._stream)
                self._pending = b""

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._lib.SherpaOnnxDestroyOnlineStream(self._stream)
            except Exception:
                pass
            try:
                self._lib.SherpaOnnxDestroyKeywordSpotter(self._spotter)
            except Exception:
                pass


# ----------------------------------------------------------------------------
# Silero VAD
# ----------------------------------------------------------------------------
class SileroVad:
    """Streaming Silero VAD (sherpa-onnx wrapper). feed() int16 PCM; collects speech segments."""

    def __init__(self, *, threshold: float = 0.35, min_silence_duration: float = 0.9,
                 min_speech_duration: float = 0.25, max_speech_duration: float = 20.0,
                 window_size: int = 512, buffer_seconds: float = 30.0,
                 model: str = SILERO_MODEL, num_threads: int = 1):
        self._lib = _load_lib()
        self.window_size = window_size
        self._closed = False
        self._lock = threading.Lock()
        self._pending = b""
        cfg = VadModelConfig()
        ctypes.memset(byref(cfg), 0, ctypes.sizeof(cfg))
        self._model_b = model.encode()
        cfg.silero_vad.model = self._model_b
        cfg.silero_vad.threshold = float(threshold)
        cfg.silero_vad.min_silence_duration = float(min_silence_duration)
        cfg.silero_vad.min_speech_duration = float(min_speech_duration)
        cfg.silero_vad.window_size = int(window_size)
        cfg.silero_vad.max_speech_duration = float(max_speech_duration)
        cfg.sample_rate = 16000
        cfg.num_threads = int(num_threads)
        cfg.provider = b"cpu"
        self._cfg = cfg
        vad = self._lib.SherpaOnnxCreateVoiceActivityDetector(byref(cfg), float(buffer_seconds))
        if not vad:
            raise RuntimeError("SherpaOnnxCreateVoiceActivityDetector failed")
        self._vad = vad

    def accept(self, pcm_bytes: bytes) -> None:
        """Feed int16 LE mono 16k PCM (any size)."""
        with self._lock:
            if self._closed:
                return
            data = self._pending + pcm_bytes
            win = self.window_size * 2
            off = 0
            while len(data) - off >= win:
                buf, n = _to_float_buf(data[off:off + win])
                self._lib.SherpaOnnxVoiceActivityDetectorAcceptWaveform(self._vad, buf, n)
                off += win
            self._pending = data[off:]

    def detected(self) -> bool:
        return bool(self._lib.SherpaOnnxVoiceActivityDetectorDetected(self._vad))

    def pop_segments(self):
        """Return completed segments as list of float sample lists (0..1 scale); pops them from VAD."""
        segs = []
        lib = self._lib
        while not lib.SherpaOnnxVoiceActivityDetectorEmpty(self._vad):
            seg = lib.SherpaOnnxVoiceActivityDetectorFront(self._vad)
            if not seg:
                break
            try:
                n = seg.contents.n
                arr = (c_float * n).from_address(ctypes.cast(seg.contents.samples, c_void_p).value)
                segs.append((int(seg.contents.start), arr[:]))
            finally:
                lib.SherpaOnnxDestroySpeechSegment(seg)
                lib.SherpaOnnxVoiceActivityDetectorPop(self._vad)
        return segs

    def flush(self) -> None:
        with self._lock:
            if not self._closed:
                self._lib.SherpaOnnxVoiceActivityDetectorFlush(self._vad)

    def reset(self) -> None:
        with self._lock:
            if not self._closed:
                self._lib.SherpaOnnxVoiceActivityDetectorReset(self._vad)
                self._pending = b""

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._lib.SherpaOnnxDestroyVoiceActivityDetector(self._vad)
            except Exception:
                pass


# ----------------------------------------------------------------------------
# Software AGC & channel helpers (int16 byte streams)
# ----------------------------------------------------------------------------
def _rms_of_int16(pcm_bytes: bytes) -> float:
    n = len(pcm_bytes) // 2
    if n == 0:
        return 0.0
    a = array.array("h")
    a.frombytes(pcm_bytes[: n * 2])
    return math.sqrt(sum(v * v for v in a) / n)


class Agc:
    """Boost-only frame AGC for 16 kHz mono int16 PCM frames (noise gated)."""

    def __init__(self, target_rms: float = 1200.0, max_gain: float = 8.0, noise_gate: float = 1.6,
                 release: float = 0.90, attack: float = 0.5, enabled: bool = True):
        self.target_rms = target_rms
        self.max_gain = max_gain
        self.noise_gate = noise_gate
        self.release = release
        self.attack = attack
        self.enabled = enabled
        self.env = 0.0
        self.noise = 60.0
        self.gain = 1.0

    def process(self, pcm_bytes: bytes) -> bytes:
        if not self.enabled:
            return pcm_bytes
        n = len(pcm_bytes) // 2
        if n == 0:
            return pcm_bytes
        a = array.array("h")
        a.frombytes(pcm_bytes[: n * 2])
        ss = 0
        for v in a:
            ss += v * v
        r = math.sqrt(ss / n)
        if r < self.noise * self.noise_gate:
            self.noise = 0.97 * self.noise + 0.03 * max(r, 10.0)
            self.gain = max(1.0, self.gain * 0.8)
            return pcm_bytes
        if r > self.env:
            self.env = self.attack * r + (1.0 - self.attack) * self.env
        else:
            self.env = self.release * self.env + (1.0 - self.release) * r
        g = min(self.max_gain, max(1.0, self.target_rms / max(self.env, 1.0)))
        self.gain = 0.7 * self.gain + 0.3 * g
        if self.gain <= 1.05:
            return pcm_bytes
        out = array.array("h", (max(-32768, min(32767, int(v * self.gain))) for v in a))
        return out.tobytes()