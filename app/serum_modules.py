"""Serum 2.0.23 module edits for the native preset builder."""

from pathlib import Path
from typing import Literal
from io import BytesIO
import math
from pydantic import BaseModel, ConfigDict, Field
import soundfile as sf
import numpy as np
import presets
from listening import require


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Route(Input):
    source: str
    target: str
    amount: float = Field(ge=-100, le=100)
    bipolar: bool = False
    aux: str | None = None
    slot: int | None = Field(None, ge=1, le=64)


class Shape(Input):
    lfo: int = Field(ge=1, le=10)
    points: list[list[float]] = Field(min_length=2, max_length=64)
    division: Literal["4bars", "2bars", "1bar", "1/2", "1/4", "1/8", "1/16", "1/32"] = (
        "1/4"
    )
    mode: Literal["trigger", "free", "envelope"] = "trigger"


class Effect(Input):
    kind: Literal["distortion", "chorus", "delay", "hall", "eq"]
    params: dict[str, float]


class Modules(Input):
    tables: dict[Literal["a", "b", "c"], str] = Field(default_factory=dict)
    lfos: list[Shape] = Field(default_factory=list, max_length=10)
    matrix: list[Route] = Field(default_factory=list, max_length=64)
    remove_routes: list[int] = Field(default_factory=list, max_length=64)
    effects: list[Effect] = Field(default_factory=list, max_length=8)
    replace_fx: bool = False


SOURCES = {
    "wheel": 1,
    "velocity": 16,
    "note": 17,
    "pressure": 18,
    "bend": 33,
    **{f"env{i + 1}": 2 + i for i in range(4)},
    **{f"lfo{i + 1}": 6 + i for i in range(10)},
    **{f"macro{i + 1}": 25 + i for i in range(8)},
}
TARGETS = {}
for i, letter in enumerate("abc"):
    for suffix, field, pid in (
        ("level", "Volume", 1),
        ("pan", "Pan", 2),
        ("fine", "Fine", 5),
        ("detune", "Detune", 26),
    ):
        TARGETS[f"osc_{letter}_{suffix}"] = ("Oscillator", i, "kParam" + field, pid)
    TARGETS[f"osc_{letter}_wt_pos"] = ("WTOsc", i, "kParamTablePos", 6)
for i in range(2):
    for suffix, field, pid in (
        ("cutoff", "Freq", 3),
        ("reso", "Reso", 4),
        ("drive", "Drive", 5),
    ):
        TARGETS[f"filter{i + 1}_{suffix}"] = ("VoiceFilter", i, "kParam" + field, pid)

DIVISIONS = ("4bars", "2bars", "1bar", "1/2", "1/4", "1/8", "1/16", "1/32")
WET = ("Wet", 0, 100)
FX = {
    "distortion": (0, "FXDistortion", dict(wet=WET, drive=("Drive", 0, 65))),
    "chorus": (
        3,
        "FXChorus",
        dict(wet=WET, feedback=("Feedback", 0, 50), depth=("Depth", 0, 1)),
    ),
    "delay": (
        4,
        "FXDelay",
        dict(wet=WET, feedback=("Feedback", 0, 60), seconds=("TimeL", 0.005, 1)),
    ),
    "hall": (
        6,
        "FXReverb",
        dict(wet=WET, size=("Size", 0, 100), decay=("Delay", 0, 45)),
    ),
    "eq": (
        7,
        "FXEQ",
        dict(
            low_hz=("Freq1", 40, 16000),
            high_hz=("Freq2", 40, 16000),
            low_db=("Gain1", -12, 6),
            high_db=("Gain2", -12, 6),
        ),
    ),
}


def params(node):
    value = node.get("plainParams", "default")
    require(
        value == "default" or isinstance(value, dict), "Malformed native parameters"
    )
    return {} if value == "default" else value


def table_info(key):
    root = presets.ROOT.parent / "Tables"
    p = root / key
    require(
        key
        and not Path(key).anchor
        and ":" not in key
        and ".." not in Path(key).parts
        and p.suffix.lower() == ".wav"
        and p.is_relative_to(root)
        and p.relative_to(root).as_posix() == key
        and p.resolve() == p
        and p.is_file()
        and p.stat().st_size <= 5 * 1024**2,
        "Choose a local Serum wavetable",
    )
    raw = p.read_bytes()
    with sf.SoundFile(BytesIO(raw)) as f:
        require(
            f.format == "WAV"
            and f.channels == 1
            and 2048 <= f.frames <= 256 * 2048
            and f.frames % 2048 == 0
            and 22050 <= f.samplerate <= 192000,
            "Need mono WAV with 1–256 cycles of 2048 samples",
        )
        data = f.read(dtype="float32")
        require(
            len(data) == f.frames
            and np.isfinite(data).all()
            and 0 < np.max(np.abs(data)) <= 2,
            "Invalid table samples",
        )
        return dict(
            cycles=f.frames // 2048,
            sample_rate=f.samplerate,
            sha256=presets.serum_rack.sha(raw),
        )


def search(query, limit):
    root = presets.ROOT.parent / "Tables"
    require(
        root.is_dir() and 1 <= limit <= 30 and len(query) <= 100,
        "Check Serum Tables and limit",
    )
    out = []
    for p in sorted(root.rglob("*.wav")):
        key = p.relative_to(root).as_posix()
        if query.casefold() in key.casefold():
            try:
                info = table_info(key)
            except (RuntimeError, OSError, ValueError):
                continue
            out.append(dict(key=key, cycles=info["cycles"]))
            if len(out) == limit:
                break
    return out


def oscillator(tree, i):
    osc = tree[f"Oscillator{i}"]
    require(
        params(osc).get("kParamType", "kOsc_WT") == "kOsc_WT",
        "Choose a wavetable oscillator",
    )
    return osc[f"WTOsc{i}"]


def set_table(tree, letter, key):
    wt = oscillator(tree, "abc".index(letter))
    require(
        set(wt)
        <= {
            "relativePathToWT",
            "numChannels",
            "numFrames",
            "sampleRate",
            "flex",
            "plainParams",
        },
        "Embedded or unsupported wavetable state",
    )
    info = table_info(key)
    wt.update(
        relativePathToWT=key,
        numChannels=1,
        numFrames=2048 * info["cycles"],
        sampleRate=info["sample_rate"],
    )
    return info["sha256"]


def set_shape(tree, shape):
    n = shape.lfo - 1
    module = tree.setdefault(f"LFO{n}", {})
    require(
        not module.get("pathData") and "kParamType" not in params(module),
        "Cannot replace a path or non-curve LFO",
    )
    require(
        not any(
            k.startswith("LFOPointModBus") and (params(v) or set(v) - {"plainParams"})
            for k, v in tree.items()
        ),
        "Preserve existing LFO point modulation",
    )
    pts = shape.points
    require(
        all(len(p) in (2, 3) and all(0 <= x <= 1 for x in p) for p in pts)
        and pts[0][0] == 0
        and pts[-1][0] == 1
        and all(a[0] < b[0] for a, b in zip(pts, pts[1:])),
        "Use increasing [phase,level,optional curvature] in 0..1 from phase 0 through 1",
    )
    # Native y is screen position. The last point terminates the last segment.
    module.update(
        curveData=dict(
            numPoints=len(pts) - 1,
            xVals=[p[0] for p in pts],
            yVals=[1 - p[1] for p in pts],
            curveVals=[p[2] if len(p) == 3 else 0.5 for p in pts],
        ),
        curveDisplayName="Custom",
        pathData={},
    )
    plain = dict(params(module))
    for key in ("Mode", "DefaultMode", "BeatSync", "Dotted", "Triplets"):
        plain.pop("kParam" + key, None)
    if shape.mode != "trigger":
        plain.update(kParamMode=shape.mode.capitalize(), kParamDefaultMode=0.0)
    plain["kParamRate"] = 100 * ((DIVISIONS.index(shape.division) + 3) / 14) ** 4
    module["plainParams"] = plain


def targets_for(tree):
    targets = dict(TARGETS)
    chain = tree.get("FXRack0", {}).get("FX", [])
    if any(f["type"] >= 13 for f in chain) or any(
        tree.get(f"FXRack{i}", {}).get("FX") for i in (1, 2)
    ):
        return targets
    for i, entry in enumerate(chain[:8]):
        for kind, (_, module, _) in FX.items():
            if module in entry and kind != "eq":
                targets[f"fx{i + 1}_wet"] = (module, i, "kParamWet", 1)
    return targets


def matrix(tree, routes, remove):
    targets = targets_for(tree)
    occupied = {
        i
        for i in range(1, 65)
        if tree.get(f"ModSlot{i - 1}", {})
        not in ({}, {"plainParams": "default"}, {"plainParams": {}})
    }
    require(
        set(remove) <= occupied and len(set(remove)) == len(remove),
        "Only remove existing slots once",
    )
    for i in remove:
        tree[f"ModSlot{i - 1}"] = {"plainParams": "default"}
    reserved = [r.slot for r in routes if r.slot is not None]
    require(
        len(set(reserved)) == len(reserved) and not set(remove).intersection(reserved),
        "Duplicate matrix slot",
    )
    free = iter(sorted(set(range(1, 65)) - (occupied - set(remove)) - set(reserved)))
    for r in routes:
        i = r.slot or next(free, None)
        require(
            i is not None and r.amount != 0, "Check available slots and nonzero amount"
        )
        require(
            r.source in SOURCES
            and (r.aux is None or r.aux in SOURCES)
            and r.target in targets,
            "Unsupported modulation source or target",
        )
        kind, index, name, pid = targets[r.target]
        if kind == "WTOsc":
            oscillator(tree, index)
        plain = {"kParamAmount": r.amount}
        if r.bipolar:
            plain["kParamBipolar"] = 1.0
        tree[f"ModSlot{i - 1}"] = dict(
            source=[SOURCES[r.source], SOURCES.get(r.aux, 0)],
            destModuleTypeString=kind,
            destModuleID=index,
            destModuleParamName=name,
            destModuleParamID=pid,
            plainParams=plain,
        )


def effect(e):
    num, name, fields = FX[e.kind]
    require(e.params and e.params.keys() <= fields.keys(), "Check effect controls")
    plain = {}
    for key, value in e.params.items():
        field, lo, hi = fields[key]
        require(lo <= value <= hi, f"{key} outside {lo}..{hi}")
        plain["kParam" + field] = value
    entry = {"type": num}
    if e.kind != "eq":
        require("wet" in e.params, "Specify wet percent")
    if e.kind == "hall":
        plain.update(kParamType="kHall")
        plain.setdefault("kParamDelay", 18.0)
    if e.kind == "delay":
        require("seconds" in e.params, "Supply delay seconds")
        plain.update(kParamBeatSync=0.0, kParamTimeR=e.params["seconds"])
        plain.setdefault("kParamFeedback", 20.0)
    if e.kind == "distortion":
        entry["flex"] = [{}, {}]
        plain.update(kParamMode="kOverdrive")
        plain.setdefault("kParamDrive", 12.0)
    entry[name] = dict(plainParams=plain)
    return entry


def apply(tree, plan):
    hashes = {
        letter: set_table(tree, letter, key) for letter, key in plan.tables.items()
    }
    require(len({s.lfo for s in plan.lfos}) == len(plan.lfos), "Duplicate LFO")
    for shape in plan.lfos:
        set_shape(tree, shape)
    require(
        not set(plan.remove_routes).intersection(r.slot for r in plan.matrix),
        "Duplicate matrix slot",
    )
    matrix(tree, [], plan.remove_routes)
    if plan.effects or plan.replace_fx:
        chain = tree["FXRack0"]["FX"]
        require(
            not any(tree.get(f"FXRack{i}", {}).get("FX") for i in (1, 2))
            and all(f["type"] < 13 for f in chain),
            "Only serial main chains supported",
        )
        if plan.replace_fx:
            require(
                not any(
                    k.startswith("ModSlot")
                    and v.get("destModuleTypeString", "").startswith("FX")
                    for k, v in tree.items()
                ),
                "Remove dependent FX routes before replacement",
            )
            chain.clear()
        require(len(chain) + len(plan.effects) <= 8, "At most eight main effects")
        chain.extend(effect(e) for e in plan.effects)
    matrix(tree, plan.matrix, [])
    return hashes


def guide():
    return dict(
        sources=list(SOURCES),
        targets=list(TARGETS),
        matrix="Append or replace explicit slot 1..64. amount -100..100. remove_routes takes slot numbers. fx1_wet through fx8_wet address supported main effects by chain position except EQ.",
        lfos="lfo 1..10. points [phase,level,optional curvature] all 0..1. Strictly increasing phase 0 through 1. Linear curvature .5.",
        tables="a/b/c to exact serum_tables key. Set osc_a_wt_pos etc separately.",
        effects="Append to main or replace_fx=true. Params use native units. Require wet except EQ, seconds for delay.",
        ranges={
            k: {n: list(bounds[1:]) for n, bounds in v[2].items()}
            for k, v in FX.items()
        },
    )


def describe(tree):
    sources = {v: k for k, v in SOURCES.items()}
    targets = {v[:3]: k for k, v in targets_for(tree).items()}
    summary = dict(matrix={}, lfos={}, effects=[], tables={})
    for i, letter in enumerate("abc"):
        wt = tree.get(f"Oscillator{i}", {}).get(f"WTOsc{i}", {})
        if wt.get("relativePathToWT"):
            summary["tables"][letter] = wt["relativePathToWT"]
    for i in range(64):
        row = tree.get(f"ModSlot{i}", {})
        if not row.get("destModuleParamName"):
            continue
        dest = (
            row.get("destModuleTypeString"),
            row.get("destModuleID"),
            row["destModuleParamName"],
        )
        source, aux = row.get("source", [0, 0])
        p = params(row)
        summary["matrix"][str(i + 1)] = dict(
            source=sources.get(source, source),
            aux=sources.get(aux, aux) or None,
            target=targets.get(dest, f"{dest[0]}{dest[1]}.{dest[2]}"),
            amount=p.get("kParamAmount", 0),
            bipolar=bool(p.get("kParamBipolar", 0)),
        )
    for i in range(10):
        mod = tree.get(f"LFO{i}", {})
        curve = mod.get("curveData", {})
        if not curve or not curve.get("xVals"):
            continue
        p = params(mod)
        rate = p.get("kParamRate", 6.25)
        sync = bool(p.get("kParamBeatSync", 1))
        division = round(14 * (max(rate, 0) / 100) ** 0.25) - 3
        summary["lfos"][str(i + 1)] = dict(
            rate=rate,
            division=DIVISIONS[division]
            if sync
            and 0 <= division < len(DIVISIONS)
            and not (p.get("kParamDotted") or p.get("kParamTriplets"))
            else None,
            mode=p.get("kParamMode", "trigger").lower(),
            sync=sync,
            points=[
                [x, 1 - y, c]
                for x, y, c in zip(
                    curve["xVals"], curve["yVals"], curve.get("curveVals", [])
                )
            ],
        )
    for item in tree.get("FXRack0", {}).get("FX", []):
        kind = next((k for k in item if k.startswith("FX")), "unknown")
        p = params(item.get(kind, {}))
        summary["effects"].append(
            dict(
                module=kind,
                values={
                    k.removeprefix("kParam"): v
                    for k, v in p.items()
                    if type(v) in (float, int, str)
                },
            )
        )
    return summary


def compare(tree, other):
    expected = describe(tree)
    saved = describe(other)
    differences = []

    def walk(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict):
            for k, v in a.items():
                walk(v, b.get(k), path + "." + k)
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for i, v in enumerate(a):
                walk(v, b[i], path + f"[{i}]")
        elif (
            isinstance(a, (int, float))
            and isinstance(b, (int, float))
            and math.isclose(a, b, abs_tol=1e-4)
        ):
            return
        elif a != b:
            differences.append(path)

    for name in expected:
        walk(expected[name], saved[name], name)
        if name in ("matrix", "lfos"):
            differences.extend(
                name + "." + i
                for i in sorted(saved[name].keys() - expected[name].keys())
            )
    return differences


def verify_tables(b, entry):
    if not entry["key"].startswith(presets.PROJECT):
        return
    import json

    path = b.folder / ("serum-" + entry["sha256"] + ".json")
    if path.is_file() and not path.is_symlink():
        receipt = json.loads(path.read_text(encoding="utf8"))
        for key, digest in receipt.get("table_hashes", {}).items():
            require(
                table_info(key)["sha256"] == digest, "Wavetable changed since design"
            )
