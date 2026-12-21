"""Local Serum 2 patch vocabulary. Create immutable variations, never patch Live memory."""

import gzip
import json
import math
import os
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

from bridge import check_copy
from listening import require
import presets
import serum_modules as sm

TABLE = "S2 Tables/Default Shapes.wav"
MAX = 16 * 1024**2
# Raw native fields observed in 2.0.23. An absent level is unspecified.
FIELDS = {
    "master": ("Global0", "kParamMasterVolume", 0, 0.5, None),
    "mono": ("Global0", "kParamMonoToggle", 0, 1, 0),
    "glide": ("Global0", "kParamPortamentoTime", 0, 2, 0),
}
for i, letter in enumerate("abc"):
    for suffix, field, low, high, default in (
        ("on", "Enable", 0, 1, int(i == 0)),
        ("level", "Volume", 0, 1, None),
        ("octave", "Octave", -3, 3, 0),
        ("fine", "Fine", -100, 100, 0),
    ):
        FIELDS[f"osc_{letter}_{suffix}"] = (
            f"Oscillator{i}",
            "kParam" + field,
            low,
            high,
            default,
        )
for i in range(2):
    FIELDS[f"filter{i + 1}_on"] = (f"VoiceFilter{i}", "kParamEnable", 0, 1, 0)
for i in range(8):
    FIELDS[f"macro{i + 1}"] = (f"Macro{i}", "kParamValue", 0, 100, 0)


def version():
    # Codex stdio servers can omit CommonProgramFiles from their environment.
    common = Path(os.environ.get("CommonProgramFiles", "C:/Program Files/Common Files"))
    path = common / "VST3/Serum2.vst3/Contents"
    info = json.loads((path / "Resources/moduleinfo.json").read_text(encoding="utf8"))
    require(
        (path / "x86_64-win/Serum2.vst3").is_file()
        and any(
            row.get("CID", "").lower() == presets.serum_rack.UID.replace("-", "")
            and row.get("Name") == "Serum 2"
            and row.get("Vendor") == "Xfer Records"
            and row.get("Version") == info["Version"]
            for row in info["Classes"]
        ),
        "Check installed Serum 2 VST3",
    )
    return info["Version"]


def init(build):
    import soundfile as sf

    table = sf.info(presets.ROOT.parent / "Tables" / TABLE)
    require(
        (table.channels, table.frames, table.samplerate) == (1, 18432, 44100),
        "Check Default Shapes table",
    )
    header = dict(
        fileType="SerumPreset",
        product="Serum2",
        productVersion=build,
        vendor="Xfer Records",
        url="https://xferrecords.com/",
        version=6.0,
        tags=["Wavetable"],
        presetAuthor="AMLL",
        presetName="Init",
        presetDescription="",
    )
    tree = dict(
        header,
        mpeEnabled=True,
        mpeConfig=0,
        mpePitchBendRange=48,
        scalars={"note": {}, "velo": {}},
    )
    tree["Global0"] = dict(plainParams={"kParamMasterVolume": 0.25})
    for i in range(3):
        osc = {"plainParams": "default"}
        for name in ("Granular", "MultiSample", "Sample", "Spectral", "WT"):
            osc[f"{name}Osc{i}"] = dict(plainParams="default")
        osc[f"WTOsc{i}"].update(
            flex={},
            numChannels=1,
            numFrames=18432,
            relativePathToWT=TABLE,
            sampleRate=44100,
        )
        tree[f"Oscillator{i}"] = osc
        tree[f"FXRack{i}"] = dict(FX=[], displayName="", plainParams="default")
    for name, n in (("Env", 4), ("VoiceFilter", 2), ("Macro", 8)):
        for i in range(n):
            tree[f"{name}{i}"] = dict(plainParams="default")
    return header, tree


def source(project, key, build):
    import serum2_preset_loader as loader

    if key is None:
        return None, *init(build)
    src = presets.serum_path(key, project)
    require(src.stat().st_size <= MAX, "Preset over 16 MiB")
    entry = presets.serum_info(key, project)
    raw = src.read_bytes()
    require(presets.serum_rack.sha(raw) == entry["sha256"], "Preset changed")
    header, tree = loader.decode_preset_bytes(raw)
    require(
        header.get("product") == "Serum2" and header.get("fileType") == "SerumPreset",
        "Native Serum 2 only",
    )
    return entry, header, tree


def plain(tree, module):
    p = tree[module]["plainParams"]
    if p == "default":
        return {}
    require(isinstance(p, dict), "Unsupported parameter map")
    return p


def get(tree, k):
    import serum2_preset_loader as loader

    if k in FIELDS:
        module, field, _, _, default = FIELDS[k]
        return plain(tree, module).get(field, default)
    p = loader.PARAMS[k]
    return p.to_stored(loader.get_param(tree, k))


def edit(tree, k, v):
    import serum2_preset_loader as loader

    require(k in FIELDS or k in loader.PARAMS, f"Unknown Serum control {k}")
    require(type(v) in (int, float) and math.isfinite(v), "Use finite numbers")
    if k == "mono" or k.endswith(("_on", "_unison", "_octave")):
        require(int(v) == v, f"Integer required for {k}")
    old = get(tree, k)
    if k in FIELDS:
        module, field, lo, hi, _ = FIELDS[k]
        require(lo <= v <= hi, f"{k} outside {lo}..{hi}")
        tree[module]["plainParams"] = {**plain(tree, module), field: float(v)}
    else:
        p = loader.PARAMS[k]
        require(p.to_stored(0) <= v <= p.to_stored(1), f"Out of range for {k}")
        loader.set_param(tree, k, p.to_norm(v))
    return old


def macro_routes(tree):
    # Observed source IDs on 2.0.23, including auxiliary modulation.
    routes = {}
    for key, slot in tree.items():
        if not key.startswith("ModSlot") or not isinstance(slot, dict):
            continue
        dest = slot.get("destModuleParamName", "")
        if not dest:
            continue
        target = f"{slot.get('destModuleTypeString', '')}{slot.get('destModuleID', '')}.{dest.removeprefix('kParam')}"
        for i, s in enumerate(slot.get("source", [])):
            if type(s) is int and 25 <= s <= 32:
                routes.setdefault(f"macro{s - 24}", []).append(
                    ("via " if i else "") + target
                )
    return routes


def advice(tree, changes):
    messages = []
    routes = macro_routes(tree)
    for k in changes:
        if k.startswith("macro") and k not in routes:
            messages.append(f"{k} has no recognized assignment")
        if k.startswith(("filter", "osc_")) and not k.endswith("_on"):
            prefix = k.rsplit("_", 1)[0] if not k.endswith("_wt_pos") else k[:-7]
            if not get(tree, prefix + "_on"):
                messages.append(f"{prefix} is off")
            if k.endswith("_detune") and get(tree, prefix + "_unison") == 1:
                messages.append(f"{prefix} has only one unison voice")
    return sorted(set(messages))


def inspect_patch(tree):
    import serum2_preset_loader as loader

    controls = {}
    for k in [*loader.PARAMS, *FIELDS]:
        try:
            value = get(tree, k)
        except (KeyError, ValueError):
            continue
        if value is not None and (value or not k.startswith("macro")):
            controls[k] = round(value, 6)
    osc = {}
    for i, letter in enumerate("abc"):
        key = f"Oscillator{i}"
        if key not in tree:
            continue
        kind = plain(tree, key).get("kParamType", "kOsc_WT")
        wt = tree[key].get(f"WTOsc{i}", {}).get("relativePathToWT")
        osc[letter] = wt if kind == "kOsc_WT" and wt else kind
    return dict(
        values=controls,
        oscillators=osc,
        macro_targets=macro_routes(tree),
        macros={
            f"macro{i + 1}": m["name"][:64]
            for i in range(8)
            if (m := tree.get(f"Macro{i}", {})).get("name")
        },
        modulations=sum(
            k.startswith("ModSlot") and bool(v.get("destModuleParamName"))
            for k, v in tree.items()
            if isinstance(v, dict)
        ),
    )


def history(folder, build, key=None):
    results = []
    for file in sorted(
        folder.glob("*-decision.json"), key=lambda f: f.stat().st_mtime, reverse=True
    ):
        if file.is_symlink() or file.stat().st_size > 8 * 1024**2:
            continue
        d = json.loads(file.read_text(encoding="utf8"))
        pair = d.get("pair", {})
        spec = pair.get("edit")
        if not isinstance(spec, dict) or spec.get("serum_build") != build:
            continue
        patch = spec["preset"]
        ref = spec.get("reference", {}).get("key")
        if key and key not in (patch["key"], ref):
            continue
        results.append(
            dict(
                key=patch["key"],
                against=ref,
                decision=d["decision"],
                rolled_back=bool(d.get("rollback"))
                or file.with_name(
                    file.name.replace("-decision.json", "-rollback.json")
                ).exists(),
                heard=d["heard"][:280],
                confidence=d["confidence"],
                ticket=pair["ticket"],
            )
        )
        if len(results) == 4:
            break
    return results


def saved_state(b, track):
    """Read persisted processor values only. A processor is not a preset file."""
    import cbor2
    import serum2_preset_loader as loader
    from live_files import clean_window

    clean_window(b.expected)
    before = b.expected.stat()
    with gzip.open(b.expected, "rb") as f:
        tracks = ET.parse(f).find("LiveSet/Tracks")
    rows = [e for e in tracks if e.tag in ("AudioTrack", "MidiTrack", "GroupTrack")]
    names = b.get("live_set tracks", "name")
    require(
        len(rows) == len(names)
        and 0 <= track < len(rows)
        and rows[track].find("Name/EffectiveName").get("Value") == names[track]["name"],
        "Check saved track identity",
    )
    matches = []
    for p in rows[track].iter("Vst3Preset"):
        uid = struct.pack(
            ">4i", *(int(p.find(f"Uid/Fields.{i}").get("Value")) for i in range(4))
        )
        if uid.hex() == presets.serum_rack.UID.replace("-", ""):
            matches.append(p)
    require(len(matches) == 1, "Need exactly one saved Serum 2 VST3 on this track")

    def decode(tag, component):
        text = matches[0].findtext(tag)
        require(text and len(text) <= MAX * 3, "Missing or large Serum state")
        h, _, raw = loader.unwrap_xferjson(bytes.fromhex(text))
        require(
            h.get("product") == "Serum2" and h.get("component") == component,
            "Unexpected plug-in state",
        )
        return h, cbor2.loads(raw)

    h, tree = decode("ProcessorState", "processor")
    _, controller = decode("ControllerState", "controller")
    check_copy(b.song(), b.expected)
    clean_window(b.expected)
    after = b.expected.stat()
    require(
        (before.st_ino, before.st_mtime_ns, before.st_size)
        == (after.st_ino, after.st_mtime_ns, after.st_size),
        "Set changed while reading",
    )
    return dict(
        track=track,
        title=controller.get("presetName", ""),
        build=h.get("productVersion"),
    ), tree


def compare_controls(tree, other):
    import serum2_preset_loader as loader

    changes = {}
    checked = 0
    for k in [*loader.PARAMS, *FIELDS]:
        try:
            expected = get(tree, k)
            actual = get(other, k)
        except (KeyError, ValueError):
            continue
        if expected is not None:
            checked += 1
            if actual is None or not math.isclose(expected, actual, abs_tol=1e-5):
                changes[k] = dict(preset=expected, saved=actual)
    return dict(checked=checked, differences=changes)


def profile(b, key, saved_track=None, modules=False):
    build = version()
    saved = None
    if saved_track is not None:
        saved, stored = saved_state(b, saved_track)
    if saved and key is None:
        entry, meta, tree = None, {}, stored
    else:
        entry, meta, tree = source(b.expected.parent, key, build)
        if saved:
            saved.update(compare_controls(tree, stored))
            if modules:
                saved["module_differences"] = sm.compare(tree, stored)
    receipt = None
    if entry:
        path = b.folder / ("serum-" + entry["sha256"] + ".json")
        if path.is_file() and not path.is_symlink():
            receipt = json.loads(path.read_text(encoding="utf8"))
    tempo = b.song()["tempo"]
    return dict(
        build=build,
        **(dict(modules=sm.describe(tree), guide=sm.guide(tree)) if modules else {}),
        preset=entry or ("saved state" if saved else "Init"),
        saved=saved,
        author=meta.get("presetAuthor", ""),
        recipe=receipt,
        **inspect_patch(tree),
        history=history(b.folder, build, key),
        units="env1..4_attack/decay/release seconds 0..32, sustain 0..1. osc_a/b/c_on 0/1, level 0..1, octave integer -3..3, fine cents -100..100, unison integer 1..16, detune 0..1, wt_pos 1..256 (WT only). filter1/2_on 0/1, cutoff 0..1, reso 0..100. macro1..8 0..100. mono 0/1, glide 0..2 seconds, master 0..0.5. Native base values, before modulation. Missing levels use synth defaults.",
        timing_ms=dict(
            sixteenth=round(15000 / tempo, 2), eighth=round(30000 / tempo, 2)
        ),
    )


def design(b, name, intent, changes, key=None, base_sha256=None, modules=None):
    import serum2_preset_loader as loader

    require(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,31}", name) and name == name.strip(),
        "Use a short ASCII title, letters, digits, spaces and hyphens",
    )
    require(
        1 <= len(intent.strip()) <= 300 and len(changes) <= 54 and (changes or modules),
        "Supply intent and up to 54 controls or modules",
    )
    build = version()
    require(build == "2.0.23", "Design validated only with Serum 2.0.23")
    project = b.expected.parent
    parent, meta, tree = source(project, key, build)
    require(
        base_sha256 == (parent and parent["sha256"]),
        "Inspect the current parent with serum_profile first",
    )
    table_hashes = {}
    sample_hashes = {}
    if parent:
        sm.verify_tables(b, parent)
        receipt = b.folder / ("serum-" + parent["sha256"] + ".json")
        if receipt.is_file() and not receipt.is_symlink():
            saved = json.loads(receipt.read_text(encoding="utf8"))
            table_hashes = saved.get("table_hashes", {})
            sample_hashes = saved.get("sample_hashes", {})
    advanced = False
    if modules:
        initial = sm.describe(tree)
        hashes = sm.apply(tree, modules, sample_hashes)
        current = sm.describe(tree)
        advanced = current != initial
        active = {v["sample"] for v in current["engines"].values()}
        sample_hashes = {k: v for k, v in sample_hashes.items() if k in active}
        table_hashes = {
            k: v for k, v in table_hashes.items() if k in current["tables"].values()
        }
        table_hashes.update({modules.tables[k]: v for k, v in hashes.items()})
    before = {k: edit(tree, k, v) for k, v in changes.items()}
    require(
        advanced
        or any(
            v is None or not math.isclose(v, changes[k], abs_tol=1e-7)
            for k, v in before.items()
        ),
        "No control changed",
    )
    loader.set_preset_metadata(
        meta,
        tree,
        presetName=name,
        presetDescription=intent,
        tags=[s for s in meta.get("tags", []) if s != "Preview"],
    )
    raw = loader.encode_preset(meta, tree)
    require(len(raw) <= MAX, "Patch too large")
    header, decoded = loader.decode_preset_bytes(raw)
    require(
        header["presetName"] == name
        and (not modules or not sm.compare(tree, decoded))
        and all(
            math.isclose(get(decoded, k), v, abs_tol=1e-6) for k, v in changes.items()
        ),
        "Patch readback failed",
    )
    loader.build_processor_state(decoded, keep_mpe=True)
    digest = presets.serum_rack.sha(raw)
    directory = project / presets.PATCHES
    dest = directory / f"{name} {digest[:16]}.SerumPreset"
    loader.build_controller_state(decoded, dest, header=header)
    check_copy(b.song(), b.expected)
    require(
        directory.resolve() == directory and dest.resolve() == dest,
        "Linked Serum directory or patch",
    )
    directory.mkdir(exist_ok=True)
    if not dest.exists():
        require(
            sum(f.stat().st_size for f in directory.glob("*.SerumPreset")) + len(raw)
            <= 128 * 1024**2,
            "Serum patch budget reached",
        )
        with dest.open("xb") as f:
            f.write(raw)
    entry = presets.serum_info(presets.PROJECT + dest.name, project)
    require(entry["sha256"] == digest, "Existing patch conflicts")
    record = dict(
        build=build, parent=parent, intent=intent, changes=changes, before=before
    )
    if modules:
        record["modules"] = modules.model_dump(exclude_defaults=True)
    if table_hashes:
        record["table_hashes"] = table_hashes
    if sample_hashes:
        record["sample_hashes"] = sample_hashes
    receipt = b.folder / ("serum-" + digest + ".json")
    if not receipt.exists():
        with receipt.open("x", encoding="utf8") as f:
            json.dump(record, f, ensure_ascii=False)
    return dict(
        **entry, path=str(dest), before=before, warnings=advice(decoded, changes)
    )
