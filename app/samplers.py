"""AMLL single-sample Simpler and Drum Rack operations.

Adapted from wstierhout 530e8e6 (chain resolution, pad bounds and sample
replacement; WSTIERHOUT-LICENSE.txt) and CanArslanDev dbdd30d (pads_from_paths).
One pinned client, including for nested Simpler operations.
"""

from pathlib import Path
import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from MCP_Server import extended_tools as live
from audio_clips import imported, source, sha, ref, match
from listening import require

SIMPLER = "OriginalSimpler"
RACK = "DrumGroupDevice"
CHAIN = "name in_note out_note choke_group mute solo"
DEVICE = "name class_name"
SAMPLE = "file_path length sample_rate start_marker end_marker gain warping warp_mode slices slicing_style slicing_sensitivity slicing_beat_division slicing_region_count"
PARAMS = "name value min max automation_state is_enabled"
TUNING = {"semitones": "Transpose", "cents": "Detune"}


class Controls(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    in_seconds: float | None = Field(default=None, ge=0)
    out_seconds: float | None = Field(default=None, gt=0)
    gain: float | None = Field(default=None, ge=0, le=1)
    semitones: int | None = Field(default=None, ge=-48, le=48, strict=True)
    cents: int | None = Field(default=None, ge=-50, le=50, strict=True)


class Voice(Controls):
    path: str
    mode: Literal["classic", "one_shot", "slicing"] = "classic"
    regions: int | None = Field(default=None, ge=2, le=64, strict=True)


class Pad(Controls):
    path: str
    note: int = Field(ge=0, le=127, strict=True)
    name: str = Field(min_length=1, max_length=48)
    choke: int = Field(default=0, ge=0, le=16, strict=True)
    mode: Literal["classic", "one_shot"] = "one_shot"


class Change(Controls):
    path: str | None = None
    mode: Literal["classic", "one_shot"] | None = None
    choke: int | None = Field(default=None, ge=0, le=16, strict=True)


def sample_props(options, frames, rate, prior=None):
    """Source seconds form a half-open interval. Live holds an inclusive last frame."""
    left = prior["start_marker"] if prior else 0
    right = prior["end_marker"] if prior else frames - 1
    if "in_seconds" in options:
        left = round(options["in_seconds"] * rate)
    if "out_seconds" in options:
        right = round(options["out_seconds"] * rate) - 1
    require(0 <= left < right < frames, "Check sample trim against file duration")
    return dict(
        start_marker=left,
        end_marker=right,
        gain=options.get("gain", prior["gain"] if prior else 0.4),
    )


def plan(voices, notes, rack):
    require(
        1 <= len(voices) <= 16 and (rack or len(voices) == 1),
        "Use one Simpler or 1–16 pads",
    )
    files = {}
    pitches = set()
    for v in voices:
        if rack:
            require(
                v["note"] not in pitches and v["name"].strip(), "Use unique named pads"
            )
            pitches.add(v["note"])
        if v["path"] not in files:
            files[v["path"]] = source(v["path"])
            require(
                sum(x["size"] for x in files.values()) <= 128 * 1024**2,
                "Use at most 128 MiB per kit",
            )
        f = files[v["path"]]
        sample_props(v, f["frames"], f["rate"])
        if v["mode"] == "slicing":
            require("regions" in v, "Give slicing a region count")
            pitches.update(range(36, 36 + v["regions"]))
        else:
            require("regions" not in v, "Regions need slicing mode")
    if pitches:
        require(
            all(n["pitch"] in pitches for n in notes),
            "Note addresses an unloaded pad or slice",
        )
    return files


def device_at(b, track, device):
    require(track >= 0 and device >= 0, "Use zero-based indices")
    obj = b.get(f"live_set tracks {track} devices {device}", DEVICE)
    require(obj["class_name"] in (SIMPLER, RACK), "Choose a Simpler or Drum Rack")
    return obj


def chains(b, rack):
    return b.get(ref(rack) + " chains", CHAIN)


def resolve(b, device, pad):
    if pad is None:
        require(
            device["class_name"] == SIMPLER, "Specify the Drum Rack pad by MIDI note"
        )
        return device, None
    require(
        device["class_name"] == RACK and 0 <= pad <= 127, "Invalid Drum Rack target"
    )
    matches = [x for x in chains(b, device) if x["in_note"] == pad]
    require(len(matches) == 1, "Choose a populated, unlayered pad")
    ch = matches[0]
    samplers = [
        d for d in b.get(ref(ch) + " devices", DEVICE) if d["class_name"] == SIMPLER
    ]
    require(len(samplers) == 1, "Choose a chain with one direct Simpler")
    return samplers[0], ch


def state(b, device, pad=None):
    d, ch = resolve(b, device, pad)
    p = ref(d)
    info, sample, params = b.read_many(
        [
            (p, "name playback_mode multi_sample_mode"),
            (p + " sample", SAMPLE),
            (p + " parameters", PARAMS),
        ]
    )
    require(
        info["multi_sample_mode"] is False
        and isinstance(sample, dict)
        and sample.get("file_path")
        and isinstance(sample["file_path"], str)
        and not any(isinstance(x, dict) and "$error" in x for x in sample.values()),
        "Need a single loaded sample",
    )
    # Live creates a new Sample object even when reloading identical bytes.
    sample.pop("$id", None)
    anchors = b.get(p + " sample warp_markers", "beat_time sample_time")
    return dict(device=info, chain=ch, sample=sample, markers=anchors, params=params)


def fingerprint_samples(b, tracks):
    """Batch sample and rack reads. A replacement changes Sample IDs even on rollback."""
    devices = [d for t in tracks for d in t["devices"]]
    racks = [d for d in devices if d["class_name"] == RACK]
    if racks:
        b.populate([(rack, "chains", ref(rack) + " chains", CHAIN) for rack in racks])
        pads = [c for r in racks for c in r["chains"]]
        b.populate(
            [
                (ch, "devices", ref(ch) + " devices", DEVICE + " is_active")
                for ch in pads
            ]
        )
        inner = [d for ch in pads for d in ch["devices"]]
        b.populate(
            [
                (d, "parameters", ref(d) + " parameters", "name value automation_state")
                for d in inner
            ]
        )
        devices += inner
    voices = [d for d in devices if d["class_name"] == SIMPLER]
    if not voices:
        return
    b.populate(
        [(d, "voice", ref(d), "playback_mode multi_sample_mode sample") for d in voices]
    )
    loaded = [d for d in voices if d["voice"].pop("sample", None)]
    b.populate([(d, "sample", ref(d) + " sample", SAMPLE) for d in loaded])
    for d in loaded:
        d["sample"].pop("$id", None)
    b.populate(
        [
            (d, "anchors", ref(d) + " sample warp_markers", "beat_time sample_time")
            for d in loaded
            if d["sample"].get("warping") is True
        ]
    )


def tune(st, key):
    rows = [x for x in st["params"] if x["name"] == TUNING[key]]
    require(len(rows) == 1, "Missing or ambiguous pitch parameter")
    return rows[0]


def describe(b, track, device, pad):
    obj = device_at(b, track, device)
    if obj["class_name"] == RACK and pad is None:
        return dict(rack=obj, pads=chains(b, obj))
    st = state(b, obj, pad)
    v = st["device"]
    return dict(
        device_id=v["$id"],
        name=v["name"],
        pad=st["chain"],
        mode=next(k for k, n in live.PLAYBACK_MODES.items() if n == v["playback_mode"]),
        sample=st["sample"],
        **{k: tune(st, k)["value"] for k in TUNING},
    )


def check_tuning(st, options):
    for k in TUNING:
        if k in options:
            x = tune(st, k)
            require(
                x["automation_state"] == 0
                and x["is_enabled"] is True
                and x["min"] <= options[k] <= x["max"],
                "Pitch control unavailable, automated or out of range",
            )


def prepare(b, spec):
    obj = device_at(b, spec["track"], spec["device"])
    st = state(b, obj, spec["pad"])
    require(
        st["device"]["$id"] == spec["device_id"],
        "Sampler changed. Inspect sampler_info again.",
    )
    opt = spec["patch"]
    require(
        opt and ("choke" not in opt or st["chain"] is not None),
        "Specify a change. Choke groups require a pad.",
    )
    check_tuning(st, opt)
    s = st["sample"]
    prior = source(s["file_path"])
    f = source(opt["path"]) if "path" in opt else None
    if f:
        require(
            not s["warping"]
            and not s["slices"]
            and s["slicing_style"] == 0
            and len(st["markers"]) <= 3
            and st["device"]["playback_mode"] != 2,
            "Preserve warped or sliced sources. Load a new instrument instead.",
        )
        require(prior["sha256"] != f["sha256"], "Same audio file")
        sample_props(opt, f["frames"], f["rate"])
    else:
        if st["device"]["playback_mode"] == 2:
            require(
                not {"mode", "in_seconds", "out_seconds"}.intersection(opt),
                "Preserve the slice map",
            )
        fields = sample_props(opt, s["length"], s["sample_rate"], s)
        require(
            not match(s, fields)
            or (
                "mode" in opt
                and live.playback_mode(opt["mode"]) != st["device"]["playback_mode"]
            )
            or ("choke" in opt and opt["choke"] != st["chain"]["choke_group"])
            or any(k in opt and tune(st, k)["value"] != opt[k] for k in TUNING),
            "Sample unchanged",
        )
    return dict(root=obj, voice=st, original=prior, file=f)


def call(b, p, method, *args):
    return b.send_command("lom_call", dict(path=p, method=method, args=list(args)))[
        "result"
    ]


def write(b, operations):
    if operations:
        result = b.send_command("batch", dict(commands=operations, stop_on_error=True))
        require(
            not result["failed"] and len(result["results"]) == len(operations),
            "Simpler update failed. Check controls and trim.",
        )


def replace(b, d, path):
    p = ref(d)
    call(b, p, "replace_sample", path)
    for _ in range(40):
        loaded = b.get(p + " sample", "file_path").get("file_path")
        if loaded == path:
            return
        time.sleep(0.05)
    raise RuntimeError("Live did not load the requested sample")


def configure(b, root, pad, options, fields, mode):
    st = state(b, root, pad)
    p = ref(st["device"])
    s = st["sample"]
    check_tuning(st, options)
    commands = []
    if st["device"]["playback_mode"] != mode:
        commands.append(live.op_set(p, "playback_mode", mode))
    props = ["start_marker", "end_marker"]
    if fields["start_marker"] >= s["end_marker"]:
        props.reverse()
    props += [k for k in fields if k not in props]
    for k in props:
        if not match(s, {k: fields[k]}):
            commands.append(live.op_set(p + " sample", k, fields[k]))
    for k in TUNING:
        if k in options:
            commands.append(live.op_set(ref(tune(st, k)), "value", options[k]))
    if "choke" in options:
        commands.append(live.op_set(ref(st["chain"]), "choke_group", options["choke"]))
    write(b, commands)
    actual = state(b, root, pad)
    require(
        actual["device"]["playback_mode"] == mode
        and match(actual["sample"], fields)
        and all(tune(actual, k)["value"] == options[k] for k in TUNING if k in options)
        and (
            "choke" not in options or actual["chain"]["choke_group"] == options["choke"]
        ),
        "Simpler control readback failed",
    )
    return actual


def create(b, tx):
    spec = tx["spec"]
    root = {
        "$id": tx["instrument"],
        "class_name": RACK if spec["instrument"] == "Drum Rack" else SIMPLER,
    }
    tx["loaded"] = []
    for v in spec["voices"]:
        f = tx["before"]["files"][v["path"]]
        path = imported(b.expected.parent, f)
        pad = v.get("note")
        if pad is not None:
            before = chains(b, root)
            call(b, ref(root), "insert_chain")
            after = chains(b, root)
            new = [ch for ch in after if ch["$id"] not in {x["$id"] for x in before}]
            require(
                len(new) == 1 and len(after) == len(before) + 1,
                "Unexpected pad insertion",
            )
            ch = ref(new[0])
            write(b, [live.op_set(ch, "in_note", pad)])
            d = call(b, ch, "insert_device", "Simpler")
        else:
            d = root
        replace(b, d, path)
        name = v.get("name", spec["name"])
        commands = [live.op_set(ref(d), "name", name)]
        if pad is not None:
            commands.append(live.op_set(ch, "name", name))
        write(b, commands)
        fields = sample_props(v, f["frames"], f["rate"])
        fields["warping"] = False
        if v["mode"] == "slicing":
            fields.update(slicing_style=2, slicing_region_count=v["regions"])
        actual = configure(b, root, pad, v, fields, live.playback_mode(v["mode"]))
        require(
            actual["sample"]["file_path"] == path
            and actual["device"]["$id"] == d["$id"]
            and actual["device"]["name"] == name,
            "Unexpected sample or device",
        )
        if v["mode"] == "slicing":
            require(
                len(actual["sample"]["slices"]) == v["regions"],
                "Unexpected slice count",
            )
        if pad is not None:
            require(
                actual["chain"]["name"] == name and actual["chain"]["out_note"] == 60,
                "Unexpected pad routing",
            )
        tx["loaded"].append(actual)


def read_new(b, tx):
    spec = tx["spec"]
    root = device_at(b, spec["track"], 0)
    require(root["$id"] == tx["instrument"], "Different sampler")
    if root["class_name"] == RACK:
        require(len(chains(b, root)) == len(spec["voices"]), "Rack changed")
    for v, expected in zip(spec["voices"], tx["loaded"], strict=True):
        actual = state(b, root, v.get("note"))
        require(
            actual == expected
            and sha(Path(actual["sample"]["file_path"]))
            == tx["before"]["files"][v["path"]]["sha256"],
            "Sampler or sample changed",
        )


def current(b, tx):
    spec = tx["spec"]
    obj = device_at(b, spec["track"], spec["device"])
    require(obj["$id"] == tx["before"]["root"]["$id"], "Different rack or Simpler")
    st = state(b, obj, spec["pad"])
    require(st["device"]["$id"] == spec["device_id"], "Different Simpler")
    return st


def fields_before(st):
    return {
        k: st["sample"][k]
        for k in (
            "start_marker",
            "end_marker",
            "gain",
            "warping",
            "warp_mode",
            "slicing_style",
            "slicing_sensitivity",
            "slicing_region_count",
            "slicing_beat_division",
        )
    }


def edit(b, tx):
    spec, old = tx["spec"], tx["before"]
    opt = spec["patch"]
    st = old["voice"]
    require(current(b, tx) == st, "Sampler changed during audition")
    f = old["file"]
    s = st["sample"]
    path = s["file_path"]
    if f:
        path = imported(b.expected.parent, f)
        fields = sample_props(opt, f["frames"], f["rate"])
        fields.update(gain=opt.get("gain", s["gain"]), warping=False)
    else:
        fields = sample_props(opt, s["length"], s["sample_rate"], s)
    require(
        sha(Path(old["original"]["path"])) == old["original"]["sha256"],
        "Prior audio file changed",
    )
    tx["owned"] = spec["device_id"]
    tx["file"] = path
    if f:
        replace(b, st["device"], path)
    mode = (
        live.playback_mode(opt["mode"])
        if "mode" in opt
        else st["device"]["playback_mode"]
    )
    tx["result"] = configure(b, old["root"], spec["pad"], opt, fields, mode)
    require(
        tx["result"]["sample"]["file_path"] == path and tx["result"] != st,
        "Sample unchanged or unexpected path",
    )


def read_edit(b, tx):
    st = current(b, tx)
    f = tx["before"]["file"] or tx["before"]["original"]
    require(
        st == tx["result"] and sha(Path(tx["file"])) == f["sha256"],
        "Sample or sampler changed",
    )
    return st


def restore(b, tx):
    spec, old = tx["spec"], tx["before"]
    prev = old["voice"]
    now = current(b, tx)
    if now == prev:
        return
    require("result" not in tx or now == tx["result"], "Sampler changed after edit")
    path = now["sample"]["file_path"]
    src = old["original"]
    require(sha(Path(src["path"])) == src["sha256"], "Prior audio file changed")
    if path != src["path"]:
        require(old["file"] and path == tx["file"], "Unexpected sample replacement")
        replace(b, prev["device"], src["path"])
    opt = {k: tune(prev, k)["value"] for k in TUNING if k in spec["patch"]}
    if "choke" in spec["patch"]:
        opt["choke"] = prev["chain"]["choke_group"]
    restored = configure(
        b,
        old["root"],
        spec["pad"],
        opt,
        fields_before(prev),
        prev["device"]["playback_mode"],
    )
    require(restored == prev, "Check sampler restoration in the test copy")
