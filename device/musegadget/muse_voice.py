#!/usr/bin/env python3
"""RK3308 unified Muse Gadget service: Hey Muse wake word + voice chat + Link control.

Replaces stock speaker_app while running (frees ~42 MB RAM and exclusive hw:0,0).
Uses a single Python process (keeps MemAvailable ~50 MB on 116 MB RK3308):
  1. Keeps LinkSession registered (register_device=True) so `xiaozhi` stays online
     and the Muse VM stays reachable without running a second Python process.
  2. Runs Meta's official libmuse_wakeword.so (ExecuTorch + ESP-NN, 16 kHz mono)
     on RK3308 physical mic ch1 (arecord hw:0,0, 8ch, 16 kHz).
  3. On "Hey Muse" detection:
       - Plays a soft local chime
       - Records speech with adaptive RMS VAD (16 kHz mono WAV)
       - Uploads via LinkSession.send_voice(..., output_modality="voice")
       - Follows reply via subscribe_chat + MuseTurn
       - Streams Muse official TTS (stream_tts) directly into mpg123 -> speaker
       - Opens a short follow-up listening window so multi-turn chat works naturally
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import ctypes
import email.utils
import io
import json
import logging
import math
import os
import queue
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path

from musegadget import __version__, commands, config, device_guide, identity, muse_api, server_hosts
from musegadget.executor import Account, Executor
from musegadget.link_client import DeviceDescription, LinkSession, Outcome
from musegadget.muse_turn import AgentStatus, MuseTurn, Reply, TaskFinished

log = logging.getLogger("muse_voice")

CAP_RATE = 16000
CAP_CHANNELS = 8
CAP_FRAME_SAMPLES = 640  # 40 ms @ 16 kHz
CAP_FRAME_BYTES = CAP_FRAME_SAMPLES * CAP_CHANNELS * 2  # 10240 bytes
CHIME_PATH = Path("/tmp/muse_wake_chime.wav")
DONE_CHIME_PATH = Path("/tmp/muse_done_chime.wav")
PREROLL_FRAMES = 10  # 0.4 s context before wake end/speech start


def sync_clock_if_needed() -> None:
    """Sync UTC system clock after cold boot (RK3308 has no RTC) so TLS certs verify."""
    if time.gmtime().tm_year >= 2025:
        return
    # 1. Optional LAN time source. Set MUSE_CLOCK_SYNC_URL to an HTTP JSON endpoint
    #    that returns {"time": {"epoch": <unix_seconds>}} (e.g. a local device with an RTC).
    local_url = os.environ.get("MUSE_CLOCK_SYNC_URL", "").strip()
    if local_url:
        try:
            raw = urllib.request.urlopen(local_url, timeout=3).read().decode()
            data = json.loads(raw)
            epoch = int((data.get("time") or {}).get("epoch") or 0)
            if epoch > 1700000000:
                ts = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
                subprocess.run(["date", "-u", "-s", ts], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                log.info("clock synced from local source %s: %s UTC", local_url, ts)
                return
        except Exception:
            pass
    # 2. Try HTTP Date headers from reliable domestic endpoints
    for url in ("http://www.baidu.com", "http://www.qq.com", "http://neverssl.com"):
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=4) as resp:
                hdr = resp.headers.get("Date")
            if hdr:
                dt = email.utils.parsedate_to_datetime(hdr)
                ts = dt.strftime("%Y-%m-%d %H:%M:%S")
                subprocess.run(["date", "-u", "-s", ts], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                log.info("clock synced from %s: %s UTC", url, ts)
                return
        except Exception:
            continue
    log.warning("could not sync clock; TLS may fail until time is set")


def make_chime(path: Path, parts: list[tuple[float, float]], amp: int = 7000) -> None:
    if path.exists():
        return
    sr = 24000
    samples = []
    for freq, dur in parts:
        n = int(sr * dur)
        for i in range(n):
            env = math.sin(math.pi * i / n)
            samples.append(int(amp * env * math.sin(2.0 * math.pi * freq * i / sr)))
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, sr, 0, "NONE", "not compressed"))
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def play_wav(path: Path, dev: str = "default") -> None:
    try:
        subprocess.run(
            ["aplay", "-q", "-D", dev, str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0,
        )
    except Exception as exc:
        log.debug("play_wav skipped: %s", exc)


def pcm_rms(pcm16: bytes) -> float:
    n = len(pcm16) // 2
    if n == 0:
        return 0.0
    s = struct.unpack(f"<{n}h", pcm16)
    return math.sqrt(sum(v * v for v in s) / n)


def extract_channel(raw_8ch: bytes, ch: int, nch: int = CAP_CHANNELS) -> bytes:
    total_samples = len(raw_8ch) // 2
    frames = total_samples // nch
    if frames == 0:
        return b""
    all_s = struct.unpack(f"<{frames * nch}h", raw_8ch[: frames * nch * 2])
    mono = all_s[ch::nch]
    return struct.pack(f"<{len(mono)}h", *mono)


def mix_channels(raw_8ch: bytes, ch: int = 1, mode: str = "ch1",
                 weights: tuple[float, ...] = (0.13, 1.0, -0.1, -0.45),
                 nch: int = CAP_CHANNELS) -> bytes:
    """Downmix an 8ch RK3308 capture frame to mono 16 kHz int16 PCM.

    ch1 : legacy single microphone (channel `ch`)
    avg4: plain average of mic channels 0..3
    mvdr: noise-covariance-whitened weighted sum of ch0..3 (weights calibrated
          offline from phase-0 corpus, normalised so the ch1 weight is 1.0;
          output level is ~0.56x ch1, restored by the boost-only AGC)
    """
    total_samples = len(raw_8ch) // 2
    frames = total_samples // nch
    if frames == 0:
        return b""
    all_s = struct.unpack(f"<{frames * nch}h", raw_8ch[: frames * nch * 2])
    if mode == "ch1":
        return struct.pack(f"<{frames}h", *all_s[ch::nch])
    c0 = all_s[0::nch]
    c1 = all_s[1::nch]
    c2 = all_s[2::nch]
    c3 = all_s[3::nch]
    if mode == "avg4":
        out = [(a + b + c + d) >> 2 for a, b, c, d in zip(c0, c1, c2, c3)]
    elif mode == "mvdr":
        w0, w1, w2, w3 = weights
        out = [max(-32768, min(32767, int(a * w0 + b * w1 + c * w2 + d * w3)))
               for a, b, c, d in zip(c0, c1, c2, c3)]
    else:
        raise ValueError(f"unknown mic mix mode: {mode}")
    return struct.pack(f"<{frames}h", *out)


class StreamAgc:
    """Boost-only streaming AGC for 40 ms int16 frames (Phase-2 front-end).

    * noise floor tracked slowly (updated only on non-speech frames)
    * envelope: instant attack on the current frame, slow release (release=0.85)
    * gain = clip(target_rms / envelope, 1, max_gain) when envelope >= noise*gate,
      otherwise 1.0 (noise-only frames are never amplified)
    """

    def __init__(self, target_rms: float = 1600.0, max_gain: float = 12.0, gate: float = 1.6,
                 release: float = 0.85, enabled: bool = True) -> None:
        self.target_rms = target_rms
        self.max_gain = max_gain
        self.gate = gate
        self.release = release
        self.enabled = enabled
        self.env = 0.0
        self.noise = 35.0
        self.gain = 1.0

    def process(self, pcm16: bytes) -> bytes:
        if not self.enabled:
            return pcm16
        n = len(pcm16) // 2
        if n == 0:
            return pcm16
        s = struct.unpack(f"<{n}h", pcm16)
        ss = 0
        for v in s:
            ss += v * v
        r = math.sqrt(ss / n)
        if r < self.noise * 2.0:
            self.noise = 0.96 * self.noise + 0.04 * max(r, 10.0)
        if r > self.env:
            self.env = r
        else:
            self.env = self.release * self.env + (1.0 - self.release) * r
        if self.env >= self.noise * self.gate:
            g = min(self.max_gain, max(1.0, self.target_rms / max(self.env, 1.0)))
        else:
            g = 1.0
        self.gain = g
        if g <= 1.02:
            return pcm16
        out = [max(-32768, min(32767, int(v * g))) for v in s]
        return struct.pack(f"<{n}h", *out)

    def reset(self) -> None:
        self.env = 0.0
        self.gain = 1.0
        self.gain_used = 1.0

    def process_stream(self, pcm16: bytes, frame_bytes: int = CAP_FRAME_SAMPLES * 2) -> bytes:
        if not self.enabled:
            return pcm16
        self.reset()
        out = []
        for i in range(0, len(pcm16), frame_bytes):
            out.append(self.process(pcm16[i:i + frame_bytes]))
            if self.gain > self.gain_used:
                self.gain_used = self.gain
        return b"".join(out)


class SherpaKwsDetector:
    """Wake-word detector backed by voice_frontend.SherpaKws (stock sherpa-onnx runtime)."""

    def __init__(self, keywords: str, threshold: float = 0.05, score: float = 2.0,
                 num_threads: int = 1, max_active_paths: int = 4) -> None:
        import voice_frontend
        self._kws = voice_frontend.SherpaKws(
            keywords=keywords, threshold=threshold, score=score,
            num_threads=num_threads, max_active_paths=max_active_paths,
        )
        self.last_keyword = ""

    def reset(self) -> None:
        self._kws.reset()

    def feed(self, pcm16: bytes) -> bool:
        fired = self._kws.feed(pcm16)
        if fired:
            self.last_keyword = self._kws.last_keyword
        return fired

    def close(self) -> None:
        self._kws.close()


def apply_gain(pcm16: bytes, gain: float) -> bytes:
    if gain == 1.0:
        return pcm16
    n = len(pcm16) // 2
    s = struct.unpack(f"<{n}h", pcm16)
    out = [max(-32768, min(32767, int(v * gain))) for v in s]
    return struct.pack(f"<{n}h", *out)


def normalize_pcm(pcm16: bytes, target_peak: int = 18000, max_gain: float = 6.0) -> bytes:
    """Gentle peak normalization so soft/far-field speech is clearly recognized."""
    n = len(pcm16) // 2
    if n == 0:
        return pcm16
    s = struct.unpack(f"<{n}h", pcm16)
    peak = max((abs(v) for v in s), default=0)
    if peak < 200 or peak >= target_peak:
        return pcm16
    gain = min(target_peak / peak, max_gain)
    if gain <= 1.1:
        return pcm16
    out = [max(-32768, min(32767, int(v * gain))) for v in s]
    log.info("normalized utterance: peak %d -> %d (gain=%.2fx)", peak, int(peak * gain), gain)
    return struct.pack(f"<{n}h", *out)


def pcm_to_wav(pcm16: bytes, sr: int = CAP_RATE) -> bytes:
    pcm16 = normalize_pcm(pcm16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, sr, 0, "NONE", "not compressed"))
        w.writeframes(pcm16)
    return buf.getvalue()


class MicReader:
    """Continuous 16 kHz mono S16LE reader from RK3308 hw:0,0 8ch array."""

    def __init__(self, *, dev: str = "hw:0,0", mic_ch: int = 1, gain: float = 1.5,
                 mix_mode: str = "ch1", weights: tuple[float, ...] = (0.13, 1.0, -0.1, -0.45),
                 agc: "StreamAgc | None" = None) -> None:
        self._dev = dev
        self._mic_ch = mic_ch
        self._gain = gain
        self._mix_mode = mix_mode
        self._weights = weights
        self._agc = agc
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=25)  # 1s buffer
        self._paused = False
        self._noise_rms = 120.0
        self._thread = threading.Thread(target=self._loop, name="alsa-mic", daemon=True)
        self._start_proc()
        self._thread.start()

    @property
    def noise_rms(self) -> float:
        return self._noise_rms

    def _start_proc(self) -> None:
        cmd = [
            "arecord", "-q", "-D", self._dev,
            "-f", "S16_LE", "-c", str(CAP_CHANNELS), "-r", str(CAP_RATE),
            "-t", "raw", "--period-time=40000", "--buffer-time=200000",
        ]
        log.info("starting mic capture: %s (ch=%d, mix=%s, gain=%.2f, agc=%s)",
                 " ".join(cmd), self._mic_ch, self._mix_mode, self._gain,
                 "on" if (self._agc is not None and self._agc.enabled) else "off")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def _kill_proc(self, proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def pause(self) -> None:
        self._paused = True
        self.drain()

    def resume(self) -> None:
        self.drain()
        self._paused = False

    def drain(self) -> None:
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def get_frame(self, timeout: float = 0.25) -> bytes | None:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def _loop(self) -> None:
        while not self._stop.is_set():
            proc = self._proc
            if proc is None or proc.stdout is None:
                time.sleep(0.2)
                self._start_proc()
                continue
            buf = bytearray()
            while len(buf) < CAP_FRAME_BYTES and not self._stop.is_set():
                chunk = proc.stdout.read(CAP_FRAME_BYTES - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
            if len(buf) < CAP_FRAME_BYTES:
                if not self._stop.is_set():
                    log.warning("arecord exited; restarting")
                    self._kill_proc(proc)
                    time.sleep(0.5)
                    self._start_proc()
                continue
            if self._paused:
                continue
            raw = bytes(buf)
            if self._mix_mode == "ch1":
                mono = extract_channel(raw, self._mic_ch)
                if self._gain != 1.0:
                    mono = apply_gain(mono, self._gain)
            else:
                mono = mix_channels(raw, self._mic_ch, self._mix_mode, self._weights)
            if self._agc is not None:
                mono = self._agc.process(mono)
            try:
                self._q.put_nowait(mono)
            except queue.Full:
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._q.put_nowait(mono)
                except queue.Full:
                    pass

    def update_noise(self, rms: float) -> None:
        # Track ambient floor slowly so VAD adapts to room noise
        if rms < self._noise_rms * 2.0:
            self._noise_rms = 0.96 * self._noise_rms + 0.04 * max(rms, 40.0)

    def close(self) -> None:
        self._stop.set()
        self._kill_proc(self._proc)
        self._proc = None


def record_utterance(
    mic: MicReader,
    *,
    wait_start_s: float = 5.0,
    silence_end_s: float = 1.3,
    max_record_s: float = 15.0,
    min_speech_s: float = 0.20,
    rms_ratio: float = 2.5,
    rms_floor: float = 160.0,
    agc: StreamAgc | None = None,
) -> bytes | None:
    """Capture one spoken utterance using adaptive RMS VAD. Returns 16 kHz mono PCM or None."""
    preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_FRAMES)
    captured: list[bytes] = []
    started = False
    speech_frames = 0
    silence_frames = 0
    t0 = time.monotonic()
    rec_start = 0.0
    max_rms = 0.0
    threshold = max(mic.noise_rms * rms_ratio, rms_floor)
    log.info("listening for speech (noise_rms=%.0f, threshold=%.0f, wait=%.1fs)",
             mic.noise_rms, threshold, wait_start_s)

    while True:
        now = time.monotonic()
        if not started and now - t0 > wait_start_s:
            log.info("no speech in %.1fs (max_rms=%.0f, noise_rms=%.0f, threshold=%.0f)",
                     wait_start_s, max_rms, mic.noise_rms, threshold)
            return None
        if started and now - rec_start > max_record_s:
            break
        frame = mic.get_frame(timeout=0.2)
        if frame is None:
            continue
        rms = pcm_rms(frame)
        if not started:
            if rms > max_rms:
                max_rms = rms
            preroll.append(frame)
            if rms >= threshold:
                speech_frames += 1
                if speech_frames >= 3:  # >= 120 ms above threshold (rejects 1-2 frame ambient pops)
                    started = True
                    rec_start = now
                    captured.extend(preroll)
                    silence_frames = 0
                    log.info("speech detected (rms=%.0f >= %.0f)", rms, threshold)
            else:
                speech_frames = 0
                mic.update_noise(rms)
                threshold = max(mic.noise_rms * rms_ratio, rms_floor)
        else:
            captured.append(frame)
            if rms >= threshold * 0.65:
                silence_frames = 0
                speech_frames += 1
            else:
                silence_frames += 1
                if silence_frames * 0.04 >= silence_end_s:
                    break

    if speech_frames * 0.04 < min_speech_s:
        log.info("utterance too short (%.2fs); ignoring", speech_frames * 0.04)
        return None
    pcm = b"".join(captured)
    if agc is not None and agc.enabled:
        pcm = agc.process_stream(pcm)
        log.info("utterance AGC: rms %.0f -> %.0f (max gain %.1fx)", pcm_rms(b"".join(captured)),
                 pcm_rms(pcm), agc.gain_used)
    log.info("recorded utterance: %.2fs (%d bytes)", len(pcm) / (CAP_RATE * 2), len(pcm))
    return pcm


async def ask_and_speak(
    session: LinkSession,
    *,
    wav_bytes: bytes | None = None,
    text: str | None = None,
    playback_dev: str = "default",
    wait_timeout_s: float = 40.0,
) -> tuple[str | None, str | None]:
    """Send voice or text to Muse with output_modality='voice', wait for reply, play TTS."""
    turn = MuseTurn()
    opened = asyncio.Event()
    reply_msg_id: str | None = None
    reply_text = ""
    done_event = asyncio.Event()
    last_activity = time.monotonic()

    async def subscriber() -> None:
        nonlocal reply_msg_id, reply_text, last_activity
        try:
            async for ev in session.subscribe_chat(session_id=None, opened=opened):
                items = turn.feed(ev)
                for item in items:
                    if isinstance(item, AgentStatus):
                        last_activity = time.monotonic()
                        if item.activity_code:
                            log.info("Muse status: %s", item.activity_code)
                    elif isinstance(item, Reply):
                        last_activity = time.monotonic()
                        if item.message_id:
                            reply_msg_id = item.message_id
                        if item.text:
                            reply_text = item.text
                        if item.done and reply_msg_id:
                            log.info("Muse reply (%s): %s", reply_msg_id, reply_text)
                            done_event.set()
                            return
                    elif isinstance(item, TaskFinished):
                        last_activity = time.monotonic()
                        if reply_msg_id:
                            done_event.set()
                            return
                if reply_msg_id and turn.complete(time.monotonic()):
                    done_event.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("subscriber error: %s", exc)
            done_event.set()

    sub_task = asyncio.create_task(subscriber())
    try:
        await asyncio.wait_for(opened.wait(), 10.0)
        if wav_bytes is not None:
            ack = await session.send_voice(wav_bytes, session_id=None, output_modality="voice")
        else:
            ack = await session.send_chat(text or "", session_id=None, output_modality="voice")
        if not ack.get("ok"):
            log.error("send failed: HTTP %s %s", ack.get("status"), ack.get("response"))
            return None, None
        resp = ack.get("response") or {}
        log.info("send ack ok: message_id=%s session_id=%s", resp.get("message_id"), resp.get("session_id"))
        pending = turn.acknowledge(resp)
        for item in pending:
            if isinstance(item, Reply):
                if item.message_id:
                    reply_msg_id = item.message_id
                if item.text:
                    reply_text = item.text
                if item.done and reply_msg_id:
                    log.info("Muse reply (%s): %s", reply_msg_id, reply_text)
                    done_event.set()
            elif isinstance(item, TaskFinished) and reply_msg_id:
                done_event.set()
        if reply_msg_id and turn.complete(time.monotonic()):
            done_event.set()

        t_start = time.monotonic()
        while not done_event.is_set():
            if time.monotonic() - t_start > wait_timeout_s:
                log.warning("timed out waiting for Muse reply")
                break
            if reply_msg_id and time.monotonic() - last_activity > 4.0 and turn.complete(time.monotonic()):
                break
            try:
                await asyncio.wait_for(done_event.wait(), 0.5)
            except asyncio.TimeoutError:
                pass
        log.info("wait loop done: reply_msg_id=%s done_set=%s elapsed=%.1fs",
                 reply_msg_id, done_event.is_set(), time.monotonic() - t_start)
    finally:
        sub_task.cancel()
        await asyncio.gather(sub_task, return_exceptions=True)

    if not reply_msg_id:
        log.warning("no assistant message_id received")
        return None, reply_text or None

    # Stream official Muse TTS MP3 straight into mpg123
    log.info("streaming TTS for %s -> mpg123", reply_msg_id)
    player = subprocess.Popen(
        ["mpg123", "-q", "-o", "alsa", "-a", playback_dev, "-"],
        stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    total = 0
    try:
        async for chunk in session.stream_tts(reply_msg_id):
            if player.stdin is not None:
                await asyncio.to_thread(player.stdin.write, chunk)
                await asyncio.to_thread(player.stdin.flush)
            total += len(chunk)
        if player.stdin is not None:
            player.stdin.close()
        await asyncio.to_thread(player.wait, 30.0)
        log.info("TTS playback done (%d bytes MP3)", total)
    except Exception as exc:
        log.error("TTS playback error (%s): %s", type(exc).__name__, exc)
        try:
            player.kill()
        except Exception:
            pass
    return reply_msg_id, reply_text


CUSTOM_GUIDE = """# Xiaozhi Speaker (Muse voice mode)

This device is a Linux smart speaker running Muse voice mode on an RK3308 SoC.

## Controlling speaker audio

- speaker.volume: set speaker playback volume from 0 to 100.
- speaker.status: check speaker mode, volume, IP, uptime, and free memory.
- speaker.announce: speak a short message aloud on the speaker.

Add your own drop-in commands under /userdata/musegadget/commands.d and describe
them in this guide so Muse knows when and how to use them.
"""


def build_device_desc(node_id: str) -> tuple[DeviceDescription, Executor]:
    account = Account.current()
    cmds_dir = Path(os.environ.get("MUSEGADGET_COMMANDS_DIR", "/userdata/musegadget/commands.d"))
    drop_ins = commands.load(cmds_dir)
    executor = Executor(account, drop_ins)
    display_name = socket.gethostname()
    guide = device_guide.check(CUSTOM_GUIDE)
    specs = executor.specs(
        node_id=node_id,
        display_name=display_name,
        version=__version__,
        guide=guide,
    )
    return DeviceDescription(node_id, display_name, __version__, specs, guide=guide), executor


class VoiceDaemon:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.stopping: asyncio.Event | None = None
        self.mic: MicReader | None = None
        self.detector = None
        self._kws: SherpaKwsDetector | None = None
        self._record_agc: StreamAgc | None = None
        self.wake_label = "Hey Muse"
        self._score_cb = None
        self._last_rms = 0.0
        self._button_wake = threading.Event()
        self._button_stop = threading.Event()
        self._wd_stop = threading.Event()
        self.session: LinkSession | None = None
        self._conn_task: asyncio.Task | None = None
        self._stop_session: asyncio.Event | None = None
        self._session_ready: asyncio.Event | None = None

    def _start_watchdog_feeder(self) -> None:
        """Keep RK3308 hardware watchdog fed while stock speaker_app is stopped."""
        if not os.path.exists("/dev/watchdog"):
            return

        def feed() -> None:
            fd = None
            try:
                fd = os.open("/dev/watchdog", os.O_WRONLY)
                log.info("hardware watchdog feeder active (/dev/watchdog)")
                while not self._wd_stop.is_set():
                    try:
                        os.write(fd, b"1")
                    except OSError:
                        break
                    self._wd_stop.wait(timeout=5.0)
            except OSError as exc:
                log.warning("could not open /dev/watchdog: %s", exc)
            finally:
                if fd is not None:
                    try:
                        # Magic close stops watchdog cleanly before handoff back to speaker_app
                        os.write(fd, b"V")
                    except OSError:
                        pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        threading.Thread(target=feed, name="wd-feed", daemon=True).start()

    def _start_button_watcher(self) -> None:
        """Watch RK3308 gpio-keys/adc-keys so any press triggers instant voice chat."""
        devs = [p for p in ("/dev/input/event1", "/dev/input/event2") if os.path.exists(p)]
        if not devs:
            return
        # Trigger wake on play/pause (164) or mic mute (248) or enter/power;
        # handle volume +/- (115/114) locally via ALSA.
        wake_codes = {164, 248, 207, 201, 116, 28, 353}

        def adjust_volume(delta: int) -> None:
            vol_file = Path("/tmp/muse_volume")
            try:
                cur = int(vol_file.read_text().strip())
            except Exception:
                cur = 70
            nxt = max(0, min(100, cur + delta))
            try:
                subprocess.run(
                    ["/userdata/musegadget/bin/speaker_post", "/api/v1/volume"],
                    input=f'{{"level":{nxt}}}'.encode(),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4.0,
                )
                log.info("physical volume button: %d -> %d", cur, nxt)
            except Exception as exc:
                log.warning("volume adjust failed: %s", exc)

        def watch() -> None:
            fds = []
            for path in devs:
                try:
                    fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
                except OSError:
                    pass
            if not fds:
                return
            log.info("button watcher active on %s (Play/Mute=talk, Vol+/Vol-=volume)", ", ".join(devs))
            try:
                while not self._button_stop.is_set():
                    try:
                        ready, _, _ = select.select(fds, [], [], 0.5)
                    except Exception:
                        continue
                    for fd in ready:
                        while True:
                            try:
                                data = os.read(fd, 24)
                            except BlockingIOError:
                                break
                            except OSError:
                                break
                            if len(data) < 24:
                                break
                            _sec, _usec, etype, code, value = struct.unpack("<qqHHi", data)
                            if etype == 1 and value == 1:
                                if code in wake_codes:
                                    log.info("physical button wake triggered (code=%d)", code)
                                    self._button_wake.set()
                                elif code == 115:
                                    adjust_volume(10)
                                elif code == 114:
                                    adjust_volume(-10)
            finally:
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        threading.Thread(target=watch, name="btn-wake", daemon=True).start()

    def _install_score_hook(self) -> None:
        """Log experimental wake scores >= 0.02 (throttled) to aid real-mic tuning."""
        det = self.detector
        if det is None or getattr(det, "_handle", None) is None:
            return
        lib = getattr(det, "_library", None)
        if lib is None or not hasattr(lib, "ww_runner_set_score_hook"):
            return
        cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_float)
        last_log = [0.0]

        def on_score(_ctx, prob: float) -> None:
            now = time.monotonic()
            if prob >= 0.02 and now - last_log[0] >= 0.25:
                last_log[0] = now
                log.info("wake score=%.3f rms=%.0f noise=%.0f",
                         prob, self._last_rms, self.mic.noise_rms if self.mic else 0.0)

        self._score_cb = cb_type(on_score)
        lib.ww_runner_set_score_hook.argtypes = [ctypes.c_void_p, cb_type, ctypes.c_void_p]
        lib.ww_runner_set_score_hook(det._handle, self._score_cb, None)

    async def _keep_session(self) -> None:
        backoff = 2.0
        while not self.stopping.is_set():
            pairing = config.load_json(config.PAIRING_FILE)
            if not pairing or not pairing.get("access_token"):
                log.error("not paired; waiting 15s")
                await asyncio.sleep(15.0)
                continue
            ident = identity.load_or_create()
            node_id = ident.paired_node_id(pairing)
            if node_id is None:
                log.error("pairing missing node_id; waiting 15s")
                await asyncio.sleep(15.0)
                continue
            api = muse_api.api_root(pairing.get("api_url_v2", ""))
            try:
                vms, st = await asyncio.to_thread(
                    muse_api.fetch_vms_with_status, pairing["access_token"], api,
                )
            except Exception as exc:
                log.warning("fetch_vms failed: %s", exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            if st != 200 or not vms:
                log.warning("fetch_vms HTTP %s; retrying in %.0fs", st, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            vm = next((v for v in vms if v.get("is_default")), vms[0])
            vm_id = muse_api.vm_session_id(vm)
            owner = config.pairing_owner(pairing)
            desc, executor = build_device_desc(node_id)
            session = LinkSession(
                noise_host=server_hosts.noise_host(pairing.get("noise_host")),
                vm_id=vm_id,
                vm_auth_token=vm["vm_auth_token"],
                register_device=True,
                device=desc,
                run_command=executor.run,
                owner_guard=lambda: config.pairing_is(owner),
            )
            self.session = session
            stop_ev = asyncio.Event()
            self._stop_session = stop_ev
            log.info("connecting LinkSession to VM %s (register_device=True)", vm_id)
            runner = asyncio.create_task(session.run(stop_ev))
            try:
                await session.wait_registered(25.0)
                self._session_ready.set()
                backoff = 2.0
                log.info("LinkSession registered and ready (Muse=%s)", session.muse_name or "?")
                outcome = await runner
                log.info("LinkSession ended: %s", outcome)
            except asyncio.CancelledError:
                stop_ev.set()
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
                raise
            except Exception as exc:
                log.warning("LinkSession error (%s): %s", type(exc).__name__, exc)
                stop_ev.set()
                try:
                    await asyncio.wait_for(runner, 2.0)
                except Exception:
                    runner.cancel()
                    await asyncio.gather(runner, return_exceptions=True)
            finally:
                self._session_ready.clear()
                if self.session is session:
                    self.session = None
            if not self.stopping.is_set():
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def _listen_for_wake(self) -> tuple[bool, str]:
        """Block until wake word / Play button / stop. Returns (woke, source)."""
        det = self.detector
        kws = self._kws
        mic = self.mic
        assert mic is not None
        is_sherpa = kws is not None
        if not is_sherpa:
            assert det is not None
            det.reset()
        self._button_wake.clear()
        mic.resume()
        if is_sherpa:
            log.info("Listening for '%s' (engine=sherpa, thr=%.3f, score=%.1f, gate=%.2fx, mix=%s, agc=%s) or Play/Mute button...",
                     self.wake_label, self.args.kws_threshold, self.args.kws_score,
                     self.args.kws_gate_ratio, self.args.mic_mix, self.args.agc)
        else:
            log.info("Listening for '%s' (engine=meta, mic=ch%d, sensitivity=%s) or Play/Mute button...",
                     self.wake_label, self.args.mic_ch, self.args.wake_sensitivity)
        preroll: collections.deque[bytes] = collections.deque(
            maxlen=max(1, int(round(self.args.kws_preroll_s / (CAP_FRAME_SAMPLES / CAP_RATE)))))
        gate_open = False
        gate_until = 0.0
        warmup_logged = False
        warmup_frames = 0
        last_hb = time.monotonic()
        while not self.stopping.is_set():
            if self._button_wake.is_set():
                self._button_wake.clear()
                return True, "button"
            frame = mic.get_frame(timeout=0.2)
            if frame is None:
                continue
            rms = pcm_rms(frame)
            self._last_rms = rms
            mic.update_noise(rms)
            if not warmup_logged:
                warmup_frames += 1
                if warmup_frames >= 15:
                    warmup_logged = True
                    log.info("mic warmup noise_rms=%.1f (engine=%s, mix=%s)",
                             mic.noise_rms, "sherpa" if is_sherpa else "meta", self.args.mic_mix)
            now = time.monotonic()
            if now - last_hb >= 30.0:
                last_hb = now
                log.info("mic idle rms=%.0f noise=%.0f gate_thr=%.0f",
                         rms, mic.noise_rms, max(mic.noise_rms * self.args.kws_gate_ratio, self.args.kws_gate_floor))
            if not is_sherpa:
                if det.feed(frame):
                    return True, "Hey Muse"
                continue
            # sherpa engine: energy-gated KWS with pre-roll + hangover (keeps CPU cost near zero in silence)
            gate_thr = max(mic.noise_rms * self.args.kws_gate_ratio, self.args.kws_gate_floor)
            active = rms >= gate_thr
            if active:
                gate_until = now + self.args.kws_hangover_s
            if active or now < gate_until:
                if not gate_open:
                    gate_open = True
                    kws.reset()
                    for f in preroll:
                        if kws.feed(f):
                            return True, "kws:" + (kws.last_keyword or self.wake_label)
                if kws.feed(frame):
                    return True, "kws:" + (kws.last_keyword or self.wake_label)
            elif gate_open:
                gate_open = False
                kws.reset()
            preroll.append(frame)
        return False, ""

    async def _voice_loop(self) -> None:
        loop = asyncio.get_running_loop()

        if self.args.text:
            await self._session_ready.wait()
            assert self.session is not None
            await ask_and_speak(self.session, text=self.args.text, playback_dev=self.args.playback_dev)
            self.stopping.set()
            return

        assert self.mic is not None

        if self.args.no_wake:
            await self._session_ready.wait()
            assert self.session is not None
            play_wav(CHIME_PATH, self.args.playback_dev)
            self.mic.drain()
            pcm = await asyncio.to_thread(
                record_utterance, self.mic, wait_start_s=8.0, rms_floor=self.args.vad_floor,
                agc=self._record_agc,
            )
            if pcm:
                await ask_and_speak(
                    self.session, wav_bytes=pcm_to_wav(pcm), playback_dev=self.args.playback_dev,
                )
            self.stopping.set()
            return

        assert self.detector is not None or self._kws is not None
        while not self.stopping.is_set():
            # run the blocking mic/KWS loop in a worker thread so the asyncio LinkSession keeps running
            woke, wake_src = await asyncio.to_thread(self._listen_for_wake)
            if not woke or self.stopping.is_set():
                break

            log.info("Wake triggered via %s! (rms=%.0f, noise=%.0f)", wake_src, self._last_rms,
                     self.mic.noise_rms if self.mic else 0.0)
            # Conversation loop: supports immediate follow-up turns without repeating wake word
            first_turn = True
            while not self.stopping.is_set():
                self.mic.pause()
                play_wav(CHIME_PATH, self.args.playback_dev)
                self.mic.resume()
                wait_s = 6.0 if first_turn else self.args.followup_s
                pcm = await asyncio.to_thread(
                    record_utterance, self.mic,
                    wait_start_s=wait_s,
                    rms_floor=self.args.vad_floor,
                    agc=self._record_agc,
                )
                self.mic.pause()
                if not pcm:
                    if not first_turn:
                        log.info("no follow-up speech; returning to '%s' listening", self.wake_label)
                    else:
                        log.info("no speech after wake; returning to '%s' listening", self.wake_label)
                        play_wav(DONE_CHIME_PATH, self.args.playback_dev)
                    break
                if not self._session_ready.is_set():
                    log.warning("Muse session not ready yet; waiting up to 10s")
                    try:
                        await asyncio.wait_for(self._session_ready.wait(), 10.0)
                    except asyncio.TimeoutError:
                        log.error("Muse session unavailable; dropping turn")
                        play_wav(DONE_CHIME_PATH, self.args.playback_dev)
                        break
                session = self.session
                if session is None:
                    break
                try:
                    await ask_and_speak(
                        session,
                        wav_bytes=pcm_to_wav(pcm),
                        playback_dev=self.args.playback_dev,
                    )
                except Exception as exc:
                    log.error("voice turn failed (%s): %s", type(exc).__name__, exc)
                    break
                first_turn = False

    async def run(self) -> int:
        self.stopping = asyncio.Event()
        self._session_ready = asyncio.Event()
        # Start watchdog feeder immediately before network/clock wait
        self._start_watchdog_feeder()
        await asyncio.to_thread(sync_clock_if_needed)
        make_chime(CHIME_PATH, [(880.0, 0.06), (1174.66, 0.09)], amp=8000)
        make_chime(DONE_CHIME_PATH, [(587.33, 0.07), (440.0, 0.08)], amp=5000)

        need_mic = not bool(self.args.text)
        self.wake_label = self.args.wake_label or self.args.kws_keywords.split("@")[-1].strip() or "你好贾维斯"
        if not self.args.no_wake and need_mic:
            if self.args.wake_engine == "sherpa":
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                t_load = time.monotonic()
                self._kws = SherpaKwsDetector(
                    self.args.kws_keywords, threshold=self.args.kws_threshold, score=self.args.kws_score,
                    num_threads=self.args.kws_threads, max_active_paths=self.args.kws_max_active,
                )
                log.info("SherpaKwsDetector loaded in %.1fs (%s, thr=%.3f, score=%.1f, threads=%d, active=%d)",
                         time.monotonic() - t_load, self.args.kws_keywords, self.args.kws_threshold,
                         self.args.kws_score, self.args.kws_threads, self.args.kws_max_active)
            else:
                from musegadget.wakeword import WakeWordDetector
                os.environ["MUSE_WAKEWORD_LIBRARY"] = self.args.wake_lib
                self.detector = WakeWordDetector(sensitivity=self.args.wake_sensitivity)
                self._install_score_hook()
                self.wake_label = "Hey Muse"
                log.info("WakeWordDetector loaded (%s, sensitivity=%s)",
                         self.args.wake_lib, self.args.wake_sensitivity)
            self._start_button_watcher()

        if need_mic:
            agc = StreamAgc(target_rms=self.args.agc_target, max_gain=self.args.agc_max_gain,
                            gate=self.args.agc_gate, enabled=(self.args.agc != "off"))
            if self.args.agc == "record":
                # boost-only AGC is applied only to captured utterances (not to the KWS stream:
                # offline sweep showed frame-level AGC slightly hurts KWS and gives no recall gain)
                self._record_agc = agc
                mic_agc = None
            else:
                self._record_agc = None
                mic_agc = agc if self.args.agc == "all" else None
            weights = tuple(float(x) for x in self.args.mvdr_weights.split(","))
            if len(weights) != 4:
                raise SystemExit("--mvdr-weights must be 4 comma separated numbers (w0,w1,w2,w3)")
            self.mic = MicReader(
                dev=self.args.capture_dev, mic_ch=self.args.mic_ch, gain=self.args.gain,
                mix_mode=self.args.mic_mix, weights=weights, agc=mic_agc,
            )

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.stopping.set)

        conn_task = asyncio.create_task(self._keep_session())
        voice_task = asyncio.create_task(self._voice_loop())
        stop_wait = asyncio.create_task(self.stopping.wait())
        try:
            done, _ = await asyncio.wait({voice_task, conn_task, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t is not stop_wait and not t.cancelled():
                    exc = t.exception()
                    if exc is not None:
                        log.error("task %s failed: %s: %s", t, type(exc).__name__, exc)
        finally:
            self._wd_stop.set()
            self._button_stop.set()
            self.stopping.set()
            if self._stop_session is not None:
                self._stop_session.set()
            for t in (voice_task, conn_task, stop_wait):
                t.cancel()
            await asyncio.gather(voice_task, conn_task, stop_wait, return_exceptions=True)
            if self.detector is not None:
                try:
                    self.detector.close()
                except Exception:
                    pass
            if self._kws is not None:
                try:
                    self._kws.close()
                except Exception:
                    pass
            if self.mic is not None:
                self.mic.close()
        return 0


def main() -> int:
    p = argparse.ArgumentParser(description="RK3308 Hey Muse unified voice + control daemon")
    p.add_argument("--text", default="", help="one-shot text prompt -> official Muse TTS playback")
    p.add_argument("--no-wake", action="store_true", help="record once without wake word")
    p.add_argument("--wake-lib", default="/userdata/musegadget/libmuse_wakeword.so")
    p.add_argument("--wake-sensitivity", default="high", choices=("low", "default", "high"))
    p.add_argument("--capture-dev", default="hw:0,0")
    p.add_argument("--playback-dev", default="default")
    p.add_argument("--mic-ch", type=int, default=1)
    p.add_argument("--gain", type=float, default=1.0)
    p.add_argument("--vad-floor", type=float, default=160.0)
    p.add_argument("--followup-s", type=float, default=6.0)
    # ---- Phase 1-3 wake-word / front-end tuning (all optional; legacy behaviour = iter00 profile) ----
    p.add_argument("--wake-engine", default="sherpa", choices=("sherpa", "meta"),
                   help="sherpa = on-device sherpa-onnx Chinese KWS (你好贾维斯); meta = legacy libmuse_wakeword (Hey Muse)")
    p.add_argument("--wake-label", default="", help="display name of wake word in logs (default: keyword text)")
    p.add_argument("--kws-keywords", default="n ǐ h ǎo j iǎ w éi s ī @你好贾维斯",
                   help="sherpa-onnx keywords line: pinyin-tokens @display text")
    p.add_argument("--kws-threshold", type=float, default=0.05)
    p.add_argument("--kws-score", type=float, default=2.0)
    p.add_argument("--kws-threads", type=int, default=1)
    p.add_argument("--kws-max-active", type=int, default=4)
    p.add_argument("--kws-gate-ratio", type=float, default=1.6, help="energy gate: rms >= noise*ratio opens KWS feed")
    p.add_argument("--kws-gate-floor", type=float, default=45.0, help="absolute floor of the energy gate")
    p.add_argument("--kws-hangover-s", type=float, default=0.60, help="keep KWS fed this long after energy drops")
    p.add_argument("--kws-preroll-s", type=float, default=0.40, help="frames replayed into KWS when the gate opens")
    p.add_argument("--mic-mix", default="mvdr", choices=("ch1", "avg4", "mvdr"), help="multi-mic downmix mode")
    p.add_argument("--mvdr-weights", default="0.23,1.78,-0.18,-0.80",
                   help="ch0,ch1,ch2,ch3 weights for --mic-mix mvdr (calibrated; level matched to ch1)")
    p.add_argument("--agc", default="record", choices=("off", "record", "all"),
                   help="boost-only software AGC: record = only on captured utterances (default), all = also on KWS stream")
    p.add_argument("--agc-target", type=float, default=1600.0)
    p.add_argument("--agc-max-gain", type=float, default=12.0)
    p.add_argument("--agc-gate", type=float, default=1.6)
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("websockets").setLevel(logging.WARNING)
    return asyncio.run(VoiceDaemon(args).run())


if __name__ == "__main__":
    raise SystemExit(main())
