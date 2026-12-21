"""Local additive wavetable synthesis and native sample engines for Serum 2."""

import hashlib
from io import BytesIO
from pathlib import Path
import re
import struct

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
import soundfile as sf
from typing import Literal

from bridge import check_copy
from listening import require
import presets

sha = presets.serum_rack.sha


class Spectrum(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    amplitudes: list[float] = Field(min_length=1, max_length=64)
    phases: list[float] = Field(default_factory=list, max_length=64)


def render(frames, cycles):
    require(
        1 <= len(frames) <= 16 and len(frames) <= cycles <= 256,
        "Use 1–16 spectra and at least as many cycles",
    )
    bins = np.zeros((len(frames), 65), dtype=complex)
    for i, frame in enumerate(frames):
        a = np.asarray(frame.amplitudes)
        ph = np.asarray(frame.phases or [0] * len(a))
        require(
            len(ph) == len(a) and np.max(abs(ph)) <= 1 and 0 < np.max(abs(a)) <= 1,
            "Check amplitudes and matching phases in turns",
        )
        bins[i, 1 : len(a) + 1] = -1j * a * np.exp(2j * np.pi * ph)
    # Interpolate complex harmonics, keeping all cycles phase-aligned.
    pos = np.linspace(0, len(frames) - 1, cycles)
    index = pos.astype(int)
    mix = (pos - index)[:, None]
    spectrum = (
        bins[index] * (1 - mix) + bins[np.minimum(index + 1, len(frames) - 1)] * mix
    )
    wave = np.fft.irfft(spectrum, n=2048, axis=1)
    return table_wav(wave)


def table_wav(wave):
    peak = np.max(np.abs(wave))
    require(np.min(np.max(abs(wave), axis=1)) > peak * 0.001, "Morph cancelled a frame")
    data = (wave * (0.95 / peak)).astype("<f4").tobytes()

    def chunk(tag, body):
        return tag + struct.pack("<I", len(body)) + body

    fmt = struct.pack("<HHIIHH", 3, 1, 44100, 176400, 4, 32)
    body = (
        b"WAVE"
        + chunk(b"fmt ", fmt)
        + chunk(b"clm ", b"<!>2048 01000000".ljust(48))
        + chunk(b"data", data)
    )
    return chunk(b"RIFF", body)


def validate_name(name):
    require(
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 -]{0,31}", name) and name == name.strip(),
        "Use a short ASCII title",
    )


def publish(b, name, raw, library, extension):
    validate_name(name)
    digest = sha(raw)
    root = presets.ROOT.parent / library
    folder = root / "AMLL"
    path = folder / f"{name} {digest[:16]}.{extension}"
    check_copy(b.song(), b.expected)
    require(
        root.is_dir() and folder.resolve() == folder and path.resolve() == path,
        "Missing library or linked asset directory/file",
    )
    folder.mkdir(exist_ok=True)
    if not path.exists():
        require(
            sum(p.stat().st_size for p in folder.iterdir() if p.is_file()) + len(raw)
            <= 128 * 1024**2,
            "AMLL asset budget reached",
        )
        with path.open("xb") as f:
            f.write(raw)
    require(
        path.stat().st_nlink == 1
        and path.stat().st_size == len(raw)
        and sha(path.read_bytes()) == digest,
        "Existing asset changed",
    )
    return dict(key=path.relative_to(root).as_posix(), sha256=digest, path=str(path))


def synthesize(b, name, frames, cycles):
    result = publish(b, name, render(frames, cycles), "Tables", "wav")
    digest = result["sha256"]
    import json

    recipe = b.folder / f"wavetable-{digest}.json"
    if not recipe.exists():
        with recipe.open("x", encoding="utf8") as f:
            json.dump(dict(cycles=cycles, frames=[x.model_dump() for x in frames]), f)
    return dict(**result, cycles=cycles)


class Engine(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["sample", "granular", "spectral", "multisample"]
    sample: str
    params: dict[str, float] = Field(default_factory=dict)


CONTROLS = {
    "sample": {},
    "granular": {
        "density": ("Density", 0.1, 200),
        "length": ("GrainLength", 0.01, 2),
        "scatter": ("RandomOffset", 0, 100),
        "pan": ("RandomPan", 0, 100),
        "pitch": ("RandomPitch", 0, 12),
        "reverse": ("RandomDir", 0, 100),
        "skew": ("WindowSkew", -100, 100),
    },
    "spectral": {
        "shift": ("SpecFltShift", -100, 100),
        "mix": ("SpecFltWetDry", 0, 100),
        "transients": ("Transients", 0, 1),
        "phase_lock": ("PhaseLock", 0, 1),
        "low_hz": ("FreqLo", 40, 16000),
        "high_hz": ("FreqHi", 40, 20000),
    },
}


def sample_info(key, validate=True):
    root = presets.ROOT.parent / "Samples"
    p = root / key
    require(
        key
        and not Path(key).anchor
        and ":" not in key
        and ".." not in Path(key).parts
        and p.is_relative_to(root)
        and p.relative_to(root).as_posix() == key
        and p.resolve() == p
        and p.suffix.lower() in (".wav", ".flac")
        and p.is_file()
        and p.stat().st_size <= 16 * 1024**2,
        "Select a local Serum WAV or FLAC",
    )
    data = p.read_bytes() if validate else None
    if validate and key.startswith("AMLL/"):
        require(p.stem.endswith(" " + sha(data)[:16]), "Imported sample changed")
    with sf.SoundFile(BytesIO(data) if validate else p) as f:
        require(
            f.channels in (1, 2)
            and f.format in ("WAV", "FLAC")
            and 22050 <= f.samplerate <= 96000
            and 2048 <= f.frames <= 30 * f.samplerate,
            "Unsupported sample layout or length",
        )
        info = dict(numFrames=f.frames, numChannels=f.channels, sampleRate=f.samplerate)
        if validate:
            x = f.read(dtype="float32")
            require(
                len(x) == f.frames and np.isfinite(x).all() and 0 < np.max(abs(x)) <= 2,
                "Invalid sample signal",
            )
    return info, sha(data) if validate else None


def search(query, limit):
    root = presets.ROOT.parent / "Samples"
    require(
        root.is_dir() and 1 <= limit <= 30 and len(query) <= 100,
        "Check Serum Samples and limit",
    )
    found = []
    for p in root.rglob("*"):
        key = p.relative_to(root).as_posix()
        if (
            p.suffix.lower() not in (".wav", ".flac")
            or query.casefold() not in key.casefold()
        ):
            continue
        try:
            meta, _ = sample_info(key, False)
        except (OSError, RuntimeError, ValueError):
            continue
        found.append(
            dict(
                key=key,
                seconds=round(meta["numFrames"] / meta["sampleRate"], 3),
                channels=meta["numChannels"],
            )
        )
        if len(found) == limit:
            break
    return found


def multisample(key):
    """Accept only the minimal key maps emitted by our importer."""
    require(
        re.fullmatch(r"AMLL/[a-zA-Z0-9][a-zA-Z0-9 -]{0,31} [a-f0-9]{16}\.sfz", key),
        "Use a generated AMLL multisample",
    )
    path = presets.ROOT.parent / "Multisamples" / key
    require(
        path.resolve() == path
        and path.is_file()
        and path.stat().st_nlink == 1
        and path.stat().st_size <= 4096,
        "Missing or linked key map",
    )
    raw = path.read_bytes()
    text = raw.decode("ascii")
    lines = text.splitlines()
    require(
        path.stem.endswith(sha(raw)[:16])
        and 2 <= len(lines) <= 17
        and lines[0] == GROUP,
        "Invalid or changed map",
    )
    files = {}
    start = 0
    hasher = hashlib.sha256(raw)
    for line in lines[1:]:
        row = re.fullmatch(
            r"<region> lokey=(\d{1,3}) hikey=(\d{1,3}) pitch_keycenter=(\d{1,3}) sample=(Voice [0-9a-f]{16}\.flac)",
            line,
        )
        require(row, "Unsupported SFZ entry")
        lo, hi, root = map(int, row.groups()[:3])
        require(start == lo <= root <= hi <= 127, "Invalid key range")
        start = hi + 1
        leaf = row[4]
        src = path.parent / leaf
        require(
            src.resolve() == src
            and src.is_file()
            and src.stat().st_nlink == 1
            and src.stat().st_size <= 16 * 1024**2,
            "Missing multisample audio",
        )
        data = src.read_bytes()
        require(sha(data)[:16] == leaf[6:22], "Multisample audio changed")
        hasher.update(data)
        with sf.SoundFile(BytesIO(data)) as f:
            require(
                f.format == "FLAC"
                and f.channels in (1, 2)
                and 22050 <= f.samplerate <= 96000
                and 2048 <= f.frames <= 30 * f.samplerate,
                "Invalid region audio",
            )
            files[leaf] = dict(
                numChannels=f.channels, numFrames=f.frames, sampleRate=f.samplerate
            )
    require(start == 128, "Incomplete key map")
    return dict(
        embedded_sfz=text,
        sfzPathRelative=key,
        files=files,
        plainParams=dict(kParamEnvAttack=0.0, kParamEnvDecay=0.0, kParamEnvRelease=0.7),
    ), hasher.hexdigest()


GROUP = "<group> amp_veltrack=0.000000 ampeg_release=0.700000"


def engine(tree, letter, request):
    from serum_modules import params

    i = "abc".index(letter)
    kind = "MultiSample" if request.kind == "multisample" else request.kind.capitalize()
    osc = tree[f"Oscillator{i}"]
    old = params(osc)
    selected = f"kOsc_{kind}"
    require(
        old.get("kParamType", "kOsc_WT")
        in ("kOsc_WT", "kOsc_Sample", "kOsc_Granular", "kOsc_Spectral"),
        "Unsupported source engine",
    )
    for k, r in tree.items():
        if (
            k.startswith("ModSlot")
            and r.get("destModuleID") == i
            and r.get("destModuleTypeString")
            in ("WTOsc", "SampleOsc", "MultiSampleOsc", "GranularOsc", "SpectralOsc")
        ):
            require(
                r["destModuleTypeString"] == kind + "Osc",
                "Remove engine-specific modulation first",
            )
    target = osc[f"{kind}Osc{i}"]
    if kind == "MultiSample":
        require(
            not request.params and set(target) <= {"plainParams"},
            "Use a fresh multisample voice without overrides",
        )
        node, digest = multisample(request.sample)
        osc[f"MultiSampleOsc{i}"] = node
        osc["plainParams"] = dict(old, kParamType=selected)
        return digest
    require(
        set(target)
        <= {
            "samplePathRelative",
            "numFrames",
            "sampleRate",
            "numChannels",
            "plainParams",
            "flex",
            "baseNote",
        },
        "Embedded sample state",
    )
    meta, digest = sample_info(request.sample)
    values = dict(params(target))
    for control, value in request.params.items():
        if control in ("scan", "start"):
            continue
        fields = CONTROLS[request.kind]
        require(control in fields, "Unknown engine parameter")
        name, lo, hi = fields[control]
        require(
            lo <= value <= hi
            and (control not in ("transients", "phase_lock") or value in (0, 1)),
            f"Invalid {control}",
        )
        values["kParam" + name] = value
    require(
        values.get("kParamFreqLo", 0) < values.get("kParamFreqHi", 22050),
        "Check spectral frequency bounds",
    )
    common = dict(old, kParamType=selected)
    for control, name, limit in (("scan", "ScanRate", 100), ("start", "Start", 99)):
        if control in request.params:
            value = request.params[control]
            require(0 <= value <= limit, "Invalid scan rate or start")
            common["kParam" + name] = value
    require(
        common.get("kParamStart", 0) < common.get("kParamEnd", 100), "Start exceeds end"
    )
    osc["plainParams"] = common
    target.update(
        meta, samplePathRelative=request.sample, plainParams=values or "default"
    )
    if kind == "Spectral":
        target.setdefault(
            "flex",
            dict(curveVals=[0.5, 0.5], numPoints=1, xVals=[0.0, 1.0], yVals=[0.5, 0.5]),
        )
    return digest


def describe(tree):
    from serum_modules import params

    out = {}
    for i, letter in enumerate("abc"):
        osc = tree.get(f"Oscillator{i}", {})
        p = params(osc)
        kind = p.get("kParamType", "").removeprefix("kOsc_")
        if kind == "MultiSample":
            node = osc.get(f"MultiSampleOsc{i}", {})
            out[letter] = dict(
                kind="multisample",
                sample=node.get("sfzPathRelative"),
                files=len(node.get("files", {})),
            )
            continue
        if kind not in ("Sample", "Granular", "Spectral"):
            continue
        node = osc.get(f"{kind}Osc{i}", {})
        out[letter] = dict(
            kind=kind.lower(),
            sample=node.get("samplePathRelative"),
            frames=node.get("numFrames"),
            channels=node.get("numChannels"),
            rate=node.get("sampleRate"),
            params={
                k.removeprefix("kParam"): v
                for k, v in params(node).items()
                if type(v) in (int, float, str)
            },
            **{k: p[k] for k in ("kParamScanRate", "kParamStart") if k in p},
        )
    return out
