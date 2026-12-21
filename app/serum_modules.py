"""Serum 2.0.23 module edits for the native preset builder."""

from pathlib import Path
from typing import Literal
from io import BytesIO
import math
from pydantic import BaseModel, ConfigDict, Field
import soundfile as sf
import numpy as np
import presets
import serum_assets as assets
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


class Split(Input):
    mode: Literal["lh", "lmh", "ms"]
    hz: list[float] = Field(default_factory=list, max_length=2)
    branches: list[list[Effect]] = Field(min_length=2, max_length=3)


class Bus(Input):
    bus: Literal[1, 2]
    sends: dict[Literal["a", "b", "c", "filter1", "filter2"], float]
    effects: list[Effect] = Field(default_factory=list, max_length=8)
    split: Split | None = None
    replace: bool = False


class Modules(Input):
    engines: dict[Literal["a", "b", "c"], assets.Engine] = Field(default_factory=dict)
    buses: list[Bus] = Field(default_factory=list, max_length=2)
    split: Split | None = None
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
    if key.startswith("AMLL/"):
        require(
            p.stem.endswith(" " + presets.serum_rack.sha(raw)[:16]),
            "Changed generated wavetable",
        )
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


# Native destination IDs observed in Windows Serum 2.0.23 patches.
FX_MOD = {
    "FXDelay": dict(
        wet=("Wet", 1),
        feedback=("Feedback", 9),
        time_l=("TimeL", 6),
        time_r=("TimeR", 7),
    ),
    "FXReverb": dict(wet=("Wet", 1), size=("Size", 2), decay=("Delay", 3)),
    "FXDistortion": dict(wet=("Wet", 1), drive=("Drive", 2)),
    "FXChorus": dict(wet=("Wet", 1), feedback=("Feedback", 7), rate=("Rate", 3)),
    "FXEQ": dict(
        low_hz=("Freq1", 1),
        high_hz=("Freq2", 2),
        low_db=("Gain1", 5),
        high_db=("Gain2", 6),
    ),
}


def targets_for(tree):
    targets = dict(TARGETS)
    for rack in range(3):
        prefix = f"bus{rack}_" if rack else ""
        chain = tree.get(f"FXRack{rack}", {}).get("FX", [])
        # Splitter headers occupy an index in the flat chain too.
        for i, entry in enumerate(chain[:8]):
            for num, module, _ in FX.values():
                if entry.get("type") != num or module not in entry:
                    continue
                for key, (field, pid) in FX_MOD[module].items():
                    targets[f"{prefix}fx{i + 1}_{key}"] = (
                        module,
                        rack * 100 + i,
                        "kParam" + field,
                        pid,
                    )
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


SENDS = {"a": 0, "b": 1, "c": 2, "filter1": 5, "filter2": 6}
SPLITS = {
    "lh": (13, "FXSplit", 2, 1),
    "lmh": (14, "FXSplit3", 3, 2),
    "ms": (15, "FXSplitMS", 2, 0),
}


def chain_edit(tree, index, effects, split, replace):
    if not (effects or split or replace):
        return
    chain = tree[f"FXRack{index}"]["FX"]
    require(
        replace or all(f["type"] < 13 for f in chain),
        "Replace an existing split explicitly",
    )
    if replace:
        require(
            not any(
                k.startswith("ModSlot")
                and v.get("destModuleTypeString", "").startswith("FX")
                and (
                    not isinstance(v.get("destModuleID"), int)
                    or v["destModuleID"] // 100 == index
                )
                for k, v in tree.items()
            ),
            "Remove dependent FX routes before replacement",
        )
        require(
            not tree[f"FXRack{index}"].get("proxyParams"),
            "Preserve existing host proxy mappings",
        )
    items = [effect(e) for e in effects]
    if split:
        num, name, count, freqs = SPLITS[split.mode]
        require(
            len(split.branches) == count
            and len(split.hz) == freqs
            and any(split.branches)
            and all(50 <= x <= 16000 for x in split.hz)
            and split.hz == sorted(set(split.hz)),
            "Check split branch and crossover counts",
        )
        p = {k: v for k, v in zip(("kParamFreq", "kParamFreq2"), split.hz)}
        branches = split.branches
        p.update(
            {
                f"kParamModuleCount{i + 1}": float(len(branch))
                for i, branch in enumerate(branches)
                if branch
            }
        )
        items.append({"type": num, name: {"plainParams": p}})
        items.extend(effect(e) for branch in branches for e in branch)
    require(
        (0 if replace else len(chain)) + len(items) <= 8,
        "At most eight entries per chain including split",
    )
    if replace:
        chain.clear()
    chain.extend(items)


def route(tree, plan):
    require(len({b.bus for b in plan.buses}) == len(plan.buses), "Duplicate bus")
    if plan.effects or plan.replace_fx or plan.split:
        chain_edit(tree, 0, plan.effects, plan.split, plan.replace_fx)
    for b in plan.buses:
        chain_edit(tree, b.bus, b.effects, b.split, b.replace)
        require(
            b.sends and all(0 <= v <= 100 for v in b.sends.values()),
            "Supply bus sends in 0..100",
        )
        for source, amount in b.sends.items():
            node = tree.setdefault(f"RoutingSlot{SENDS[source]}", {})
            node["plainParams"] = {**params(node), f"kParamFXBus{b.bus}Level": amount}


def apply(tree, plan, sample_hashes=None):
    require(
        not (plan.engines.keys() & plan.tables.keys()),
        "One oscillator engine at a time",
    )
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
    for letter, request in plan.engines.items():
        digest = assets.engine(tree, letter, request)
        if sample_hashes is not None:
            sample_hashes[request.sample] = digest
    route(tree, plan)
    matrix(tree, plan.matrix, [])
    return hashes


def guide(tree=None):
    return dict(
        sources=list(SOURCES),
        engines="a/b/c: sample, granular, spectral or generated multisample. Use serum_import. scan 0..100 and start 0..99 except multisample.",
        engine_ranges={
            k: {n: list(bounds[1:]) for n, bounds in v.items()}
            for k, v in assets.CONTROLS.items()
        },
        buses="bus 1 or 2, sends from a/b/c/filter1/filter2 in 0..100. Effects append unless replace=true.",
        split="lh: low/high; lmh: low/mid/high; ms: mid/side. One effects list per branch, hz array with 1/2/0 crossovers respectively.",
        targets=list(targets_for(tree or {})),
        matrix="Append or replace slot 1..64, amount -100..100. remove_routes takes slot numbers. fx1_wet, bus1_fx2_feedback etc use one-based chain positions including splitters. Inspect targets for this patch.",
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
    targets = {v: k for k, v in targets_for(tree).items()}
    summary = dict(
        matrix={},
        lfos={},
        effects=[],
        tables={},
        engines=assets.describe(tree),
        buses={},
    )
    for i, letter in enumerate("abc"):
        wt = tree.get(f"Oscillator{i}", {}).get(f"WTOsc{i}", {})
        if letter not in summary["engines"] and wt.get("relativePathToWT"):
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
            target=targets.get(
                (*dest, row.get("destModuleParamID")), f"{dest[0]}{dest[1]}.{dest[2]}"
            ),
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
    summary["effects"] = chain_info(tree, 0)
    for i in (1, 2):
        sends = {
            k: params(tree.get(f"RoutingSlot{v}", {})).get(f"kParamFXBus{i}Level", 0)
            for k, v in SENDS.items()
        }
        effects = chain_info(tree, i)
        if any(sends.values()) or effects:
            summary["buses"][str(i)] = dict(sends=sends, effects=effects)
    return summary


def chain_info(tree, index):
    result = []
    for item in tree.get(f"FXRack{index}", {}).get("FX", []):
        kind = next((k for k in item if k.startswith("FX")), "unknown")
        p = params(item.get(kind, {}))
        result.append(
            dict(
                module=kind,
                values={
                    k.removeprefix("kParam"): v
                    for k, v in p.items()
                    if type(v) in (float, int, str)
                },
            )
        )
    return result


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
        if name in ("matrix", "lfos", "buses", "engines"):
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
        for key, digest in receipt.get("sample_hashes", {}).items():
            read = assets.multisample if key.endswith(".sfz") else assets.sample_info
            require(read(key)[1] == digest, "Sample changed since design")
