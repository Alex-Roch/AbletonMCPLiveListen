"""Read bounded local audio and publish immutable Serum library assets."""

import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf

from bridge import check_copy
from listening import require
import serum_assets as assets
import presets

Mode = Literal["sample", "granular", "spectral", "wavetable", "multisample"]
Method = Literal["harmonics", "cycles"]
FORMATS = {
    ".wav": {"WAV", "WAVEX"},
    ".flac": {"FLAC"},
    ".aif": {"AIFF"},
    ".aiff": {"AIFF"},
    ".ogg": {"OGG"},
    ".mp3": {"MP3"},
}


def read_region(path, start, end):
    src = Path(path)
    require(
        src.is_absolute()
        and not src.drive.startswith("\\\\")
        and ":" not in str(src)[len(src.drive) :]
        and ".." not in src.parts
        and src.suffix.lower() in FORMATS
        and src.resolve() == src
        and src.is_file()
        and src.stat().st_size <= 128 * 1024**2,
        "Use an absolute, unlinked local WAV, FLAC, AIFF, OGG or MP3 up to 128 MiB",
    )
    with src.open("rb") as stream:
        # Use the same bytes for decoding and provenance.
        raw = stream.read(128 * 1024**2 + 1)
    require(len(raw) <= 128 * 1024**2, "Input changed size")
    with sf.SoundFile(BytesIO(raw)) as f:
        require(
            f.format in FORMATS[src.suffix.lower()]
            and f.channels in (1, 2)
            and 8000 <= f.samplerate <= 192000,
            "Expected mono/stereo at 8–192 kHz",
        )
        sr = f.samplerate
        require(
            math.isfinite(start) and start >= 0 and (end is None or math.isfinite(end)),
            "Check trim times",
        )
        first = round(start * sr)
        last = f.frames if end is None else round(end * sr)
        require(
            0 <= first < last <= f.frames and 16 <= last - first <= 30 * sr,
            "Select 16 frames to 30 seconds within the file",
        )
        f.seek(first)
        x = f.read(last - first, dtype="float32", always_2d=True)
    require(
        len(x) == last - first
        and np.isfinite(x).all()
        and np.max(np.ptp(x, axis=0)) > 1e-6,
        "Invalid, constant or silent signal",
    )
    return x, dict(
        sha256=hashlib.sha256(raw).hexdigest(),
        rate=sr,
        channels=x.shape[1],
        frames=[first, last],
    )


def table(signal, sr, method, cycles, root_note):
    x = signal.mean(axis=1, dtype="float64")
    require(
        1 <= cycles <= 256 and np.ptp(x) > 1e-6,
        "Choose 1–256 cycles and a non-silent mono sum",
    )
    if method == "cycles":
        from scipy.signal import resample

        require(
            len(x) % cycles == 0 and len(x) // cycles >= 16,
            "For cycles, select an exact multiple of the cycle count",
        )
        data = x.reshape(cycles, -1)
        data = data - data.mean(axis=1, keepdims=True)
        return assets.table_wav(resample(data, 2048, axis=1))
    require(
        method == "harmonics" and 12 <= root_note <= 108,
        "Specify a MIDI root note from 12 through 108",
    )
    # Analyse eight periods per frame. Use common sine phase so morphing
    # interpolates timbre instead of cancelling arbitrary source phases.
    fundamental = 440 * 2 ** ((root_note - 69) / 12)
    width = round(8 * sr / fundamental)
    require(
        width >= 16 and len(x) >= width,
        "Select at least eight periods of the root note",
    )
    taper = np.hanning(width)
    offsets = np.linspace(0, len(x) - width, cycles).round().astype(int)
    harmonics = np.arange(1, min((width - 1) // 16, 1023) + 1)
    bins = np.zeros((cycles, 1025), dtype=complex)
    for i, j in enumerate(offsets):
        y = x[j : j + width]
        mag = abs(np.fft.rfft((y - y.mean()) * taper))
        bins[i, harmonics] = -1j * mag[8 * harmonics]
    peak = np.abs(bins).max(axis=1)
    good = np.flatnonzero(peak > max(peak.max() * 0.001, 1e-8))
    require(len(good), "No harmonics detected. Check root and trim")
    # A decaying sample should not create silent frames at the end of the table.
    nearest = good[np.argmin(abs(np.arange(cycles)[:, None] - good), axis=1)]
    data = np.fft.irfft(bins[nearest], n=2048, axis=1)
    return assets.table_wav(data / np.max(abs(data), axis=1, keepdims=True))


def sample(x, sr):
    target = (
        sr
        if 22050 <= sr <= 96000 and len(x) * x.shape[1] * 3 <= 14 * 1024**2
        else 48000
    )
    if sr != target:
        from scipy.signal import resample_poly

        divisor = math.gcd(sr, target)
        x = resample_poly(x, target // divisor, sr // divisor, axis=0)
    pad = max(0, 2048 - len(x))
    if pad:
        x = np.pad(x, ((0, pad), (0, 0)))
    peak = float(np.max(abs(x)))
    require(math.isfinite(peak) and peak > 1e-7, "No usable sample signal")
    gain = 0.999 / peak if peak >= 1 else 1.0
    buf = BytesIO()
    sf.write(buf, x * gain, target, format="FLAC", subtype="PCM_24")
    raw = buf.getvalue()
    require(len(raw) <= 16 * 1024**2, "Choose a shorter region")
    decoded, rate = sf.read(BytesIO(raw), always_2d=True, dtype="float32")
    require(
        rate == target
        and decoded.shape == x.shape
        and np.max(abs(decoded - x * gain)) < 2e-7
        and np.max(abs(decoded)) > 0,
        "Sample readback failed",
    )
    return raw, dict(
        rate=target,
        frames=len(x),
        pad_frames=pad,
        gain_db=round(20 * math.log10(gain), 4),
    )


def keymap(b, name, raw, root_note, zones):
    require(
        0 <= root_note <= 127
        and len(zones) <= 15
        and len({root_note, *zones.values()}) == len(zones) + 1,
        "Use up to 16 unique root notes",
    )
    voices = {root_note: raw}
    for key, pitch in zones.items():
        require(
            0 <= pitch <= 127 and key.startswith("AMLL/") and key.endswith(".flac"),
            "Use imported FLAC keys and MIDI roots",
        )
        _, expected = assets.sample_info(key)
        data = (presets.ROOT.parent / "Samples" / key).read_bytes()
        require(assets.sha(data) == expected, "Changed sample")
        voices[pitch] = data
    roots = sorted(voices)
    start = 0
    lines = [assets.GROUP]
    for i, pitch in enumerate(roots):
        end = (pitch + roots[i + 1]) // 2 if i + 1 < len(roots) else 127
        audio = assets.publish(b, "Voice", voices[pitch], "Multisamples", "flac")
        lines.append(
            f"<region> lokey={start} hikey={end} pitch_keycenter={pitch} sample={Path(audio['path']).name}"
        )
        start = end + 1
    result = assets.publish(
        b, name, ("\n".join(lines) + "\n").encode("ascii"), "Multisamples", "sfz"
    )
    assets.multisample(result["key"])
    return result


def ingest(
    b,
    path,
    name,
    mode,
    oscillator="a",
    in_seconds=0.0,
    out_seconds=None,
    method="harmonics",
    cycles=64,
    root_note=60,
    additional_zones=None,
):
    check_copy(b.song(), b.expected)
    assets.validate_name(name)
    require(
        mode in ("sample", "granular", "spectral", "wavetable", "multisample")
        and oscillator in ("a", "b", "c"),
        "Choose a supported voice",
    )
    require(
        not additional_zones or mode == "multisample",
        "Additional zones require multisample",
    )
    x, src = read_region(path, in_seconds, out_seconds)
    if mode == "wavetable":
        raw = table(x, src["rate"], method, cycles, root_note)
        result = assets.publish(b, name, raw, "Tables", "wav")
        info = dict(
            method=method,
            cycles=cycles,
            root_note=root_note if method == "harmonics" else None,
        )
        modules = {"tables": {oscillator: result["key"]}}
    else:
        raw, info = sample(x, src["rate"])
        if mode == "multisample":
            result = keymap(b, name, raw, root_note, additional_zones or {})
            info.update(root_note=root_note, additional_zones=additional_zones or {})
        else:
            result = assets.publish(b, name, raw, "Samples", "flac")
        modules = {"engines": {oscillator: dict(kind=mode, sample=result["key"])}}
    record = dict(
        source=src, key=result["key"], sha256=result["sha256"], conversion=info
    )
    receipt = b.folder / (
        "import-" + assets.sha(json.dumps(record, sort_keys=True).encode()) + ".json"
    )
    if not receipt.exists():
        with receipt.open("x", encoding="utf8") as stream:
            json.dump(record, stream)
    return dict(**record, path=result["path"], modules=modules)
