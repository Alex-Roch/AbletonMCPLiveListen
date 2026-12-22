"""A non-destructive, fixed-tempo Arrangement excerpt and comparison pipeline."""

from dataclasses import asdict, dataclass
import hashlib
import io
import json
import math
from pathlib import Path
import time
import numpy as np
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError


class CheckFailed(RuntimeError, ToolError):
    """An anticipated safety or quality stop that the MCP caller should see."""


def require(ok, message):
    if not ok:
        raise CheckFailed(message)


def save(path, data):
    with Path(path).open("x", encoding="utf8") as f:
        json.dump(data, f, indent=2, allow_nan=False)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Range:
    bar: int
    bars: int
    bpm: float
    meter: tuple = (4, 4)
    pre: float = 1
    tail: float = 0  # beats of subsequent context

    def __post_init__(self):
        require(self.bar >= 1, f"bar counts from 1, got {self.bar}")
        require(
            1 <= self.bars <= 16,
            f"Record 1 to 16 bars at a time, got {self.bars}. Hear a longer passage in parts",
        )
        require(0 <= self.pre <= 4, f"pre takes 0 to 4 bars, got {self.pre:g}")
        require(0 <= self.tail <= 16, f"tail takes 0 to 16 beats, got {self.tail:g}")
        require(
            20 <= self.bpm <= 999 and all(0 < n <= 64 for n in self.meter),
            "Unsupported tempo or meter",
        )
        seconds = self.seconds(self.length)
        require(
            seconds <= 65,
            f"This lasts {seconds:.0f} s with its lead-in and tail. Stay within 65 s",
        )

    @property
    def measure(self):
        return 4 * self.meter[0] / self.meter[1]

    @property
    def start(self):
        return (self.bar - 1) * self.measure

    @property
    def first(self):
        return max(0.0, self.start - self.measure * self.pre)

    @property
    def end(self):
        return self.start + self.bars * self.measure

    @property
    def length(self):
        return self.end + self.tail - self.first

    def seconds(self, beats):
        return beats * 60 / self.bpm


def stats(x):
    require(len(x) and np.isfinite(x).all(), "Empty or non-finite audio")
    rms = np.sqrt(np.mean(x**2, axis=0))
    return dict(
        peak=float(np.abs(x).max()),
        at_full_scale=int((np.abs(x) >= 0.99996).sum()),
        rms_dbfs=np.round(20 * np.log10(np.maximum(rms, 1e-12)), 3).tolist(),
        silent=bool(np.max(rms) < 1e-5),
    )


def ready(path, timeout=3, expected_seconds=None):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            s = path.stat()
            state = (s.st_size, s.st_mtime_ns)
            if state == last:
                info = sf.info(path)
                if info.frames and (
                    expected_seconds is None
                    or abs(info.duration - expected_seconds) < 0.12
                ):
                    return info
            last = state
        except (OSError, RuntimeError):
            pass
        time.sleep(0.04 if expected_seconds is not None else 0.12)
    raise RuntimeError("Recording never settled")


def excerpt(raw, span, out, clip_start, elapsed, mode, *, verified=None):
    raw = Path(raw).resolve(strict=True)
    info = verified if verified is not None else ready(raw)
    before = raw.stat()
    sr = info.samplerate
    require(info.channels == 2 and 8000 <= sr <= 192000, "Expected stereo, 8–192 kHz")
    require(abs(clip_start - span.first) < 0.001, "Unexpected recording start")
    a, b, c = [
        round(span.seconds(beat - span.first) * sr)
        for beat in (span.start, span.end, span.end + span.tail)
    ]
    require(
        c <= info.frames <= c + sr * 3,
        "Short or excessive take, check tempo and driver",
    )
    audio, rate = sf.read(raw, always_2d=True)
    require(len(audio) == info.frames and sr == rate, "File changed while reading")
    x = audio[a:b]
    with raw.open("rb") as f:
        checksum = hashlib.file_digest(f, "sha256").hexdigest()
    after = raw.stat()
    require(
        (before.st_size, before.st_mtime_ns, before.st_ino)
        == (after.st_size, after.st_mtime_ns, after.st_ino),
        "Recording changed during validation",
    )
    report = dict(
        mode=mode,
        raw=str(raw),
        raw_sha256=checksum,
        capture_seconds=round(elapsed, 3),
        request=asdict(span),
        requested_beats=[span.start, span.end],
        capture_beats=[span.first, span.end + span.tail],
        clip_start=clip_start,
        requested_frames=[a, b],
        frames=info.frames,
        rate=sr,
        channels=info.channels,
        seconds=info.duration,
        format=info.subtype,
        overshoot_frames=info.frames - c,
        requested=stats(x),
        whole=stats(audio),
    )
    out.mkdir(parents=True, exist_ok=False)
    save(out / "quality.json", report)
    require(not report["requested"]["silent"], "Silent request, inspect routing")
    sf.write(out / "range.wav", x, sr, subtype="FLOAT")
    if c > b:
        sf.write(out / "with-tail.wav", audio[a:c], sr, subtype="FLOAT")
    return report


def subrange(take, source, span, out):
    """Copy exact float frames from a verified context. Retain the actual capture metadata."""
    report = take["report"]
    parent = Path(take["directory"])
    rate = report["rate"]
    first, last, end = [
        round(span.seconds(beat - span.first) * rate)
        for beat in (span.start, span.end, span.end + span.tail)
    ]
    origin = report["requested_frames"][0]
    path = parent / ("with-tail.wav" if source.tail else "range.wav")
    require(first >= origin and last > first and end >= last, "Invalid cached interval")
    samples, sr = sf.read(
        path, start=first - origin, frames=end - first, always_2d=True
    )
    require(sr == rate and samples.shape == (end - first, 2), "Incomplete cached audio")
    requested = samples[: last - first]
    quality = stats(requested)
    require(
        not quality["silent"] and np.isfinite(samples).all(), "Invalid cached audio"
    )
    derived = dict(
        report,
        request=asdict(span),
        requested_beats=[span.start, span.end],
        requested_frames=[first, last],
        requested=quality,
        context_take=parent.parent.name,
        context_seconds=report["capture_seconds"],
        capture_seconds=0,
    )
    out.mkdir(parents=True, exist_ok=False)
    sf.write(out / "range.wav", requested, rate, subtype="FLOAT")
    if span.tail:
        sf.write(out / "with-tail.wav", samples, rate, subtype="FLOAT")
    save(out / "quality.json", derived)
    return dict(directory=str(out), report=derived, reused=True)


def compare(a, b, matched=False):
    from scipy.signal import correlate, correlation_lags

    q, r = [json.loads((p / "quality.json").read_text()) for p in (a, b)]
    require(
        all(q[k] == r[k] for k in ("mode", "request", "requested_frames", "rate")),
        "Different ranges",
    )
    x, y = [sf.read(p / "range.wav", always_2d=True)[0] for p in (a, b)]
    sr = q["rate"]
    require(x.shape == y.shape and len(x) > sr // 5, "Range mismatch")
    # Check on the unchanged opening or common material, never slide a musical edit into time.
    signals = [v[: sr * 8] for v in (x, y)]
    cc = sum(
        correlate(signals[1][:, ch], signals[0][:, ch], method="fft") for ch in (0, 1)
    )
    lags = correlation_lags(len(signals[1]), len(signals[0]))
    idx = np.argmax(np.where(np.abs(lags) <= sr // 10, cc, -np.inf))
    score = cc[idx] / np.sqrt(np.sum(signals[0] ** 2) * np.sum(signals[1] ** 2))
    require(
        abs(lags[idx]) <= max(2, sr // 2000) and score > 0.4,
        f"Untrusted alignment ({lags[idx]} frames, correlation {score:.3f}), recapture",
    )
    rms = np.array([np.sqrt(np.mean(v**2)) for v in (x, y)])
    gains = rms.min() / rms if matched else np.ones(2)
    if matched:
        for name, v, g in zip(("A", "B"), (x, y), gains):
            dest = b / ("matched-" + name + ".wav")
            require(not dest.exists(), "Matched pair already exists")
            sf.write(dest, v * g, sr, subtype="FLOAT")
        from retention import matched as mark_matched

        mark_matched(b)
    return dict(
        lag_frames=int(lags[idx]),
        correlation=float(score),
        gains=gains.tolist(),
        delta_db=float(20 * np.log10(rms[1] / rms[0])),
    )


def resampled(x, sr):
    from scipy.signal import resample_poly

    require(0 < len(x) <= sr * 65 and np.isfinite(x).all(), "Invalid listening copy")
    g = math.gcd(sr, 24000)
    y = resample_poly(x, 24000 // g, sr // g, axis=0)
    require(np.isfinite(y).all(), "Invalid resampled audio")
    return y


def encode_previews(blocks):
    """One attenuation for this entire delivery, including both sides of a pair."""
    peak = max(float(np.abs(y).max()) for y in blocks)
    gain = 10 ** (-1 / 20) / peak if peak >= 32767 / 32768 else 1.0
    return [pcm(y * gain) for y in blocks], dict(
        preview_gain_db=round(20 * math.log10(gain), 5),
        resampled_peak=peak,
        headroom_db=round(-20 * math.log10(peak * gain), 5) if peak else None,
    )


def pcm(y):
    f = io.BytesIO()
    sf.write(f, y, 24000, format="WAV", subtype="PCM_16")
    return f.getvalue()


def native(path):
    return encode_previews([resampled(*sf.read(path, always_2d=True))])[0][0]
