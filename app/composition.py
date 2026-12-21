"""Bounded Arrangement edits with durable request identity and inverse checks."""

import uuid
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

import anyio
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

import edits
import samplers
import efficient
import note_edits
import track_ops
from bridge import check_copy, CLIP
from listening import CheckFailed, Range, compare, digest, require, save


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    pitch: int = Field(ge=0, le=127, strict=True)
    velocity: int = Field(ge=1, le=127, strict=True)
    start_time: float = Field(ge=0)
    duration: float = Field(gt=0)


def note_row(value):
    if isinstance(value, (tuple, list)) and len(value) == 4:
        return dict(
            zip(("pitch", "start_time", "duration", "velocity"), value, strict=True)
        )
    return value


NoteInput = Annotated[
    Note,
    BeforeValidator(
        note_row,
        json_schema_input_type=Note
        | Annotated[list[float], Field(min_length=4, max_length=4)],
    ),
]


class NotePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    note_id: int = Field(ge=0, strict=True)
    pitch: int | None = Field(default=None, ge=0, le=127, strict=True)
    velocity: int | None = Field(default=None, ge=1, le=127, strict=True)
    velocity_deviation: int | None = Field(default=None, ge=-127, le=127, strict=True)
    release_velocity: int | None = Field(default=None, ge=0, le=127, strict=True)
    start_time: float | None = Field(default=None, ge=0)
    duration: float | None = Field(default=None, gt=0)
    probability: float | None = Field(default=None, ge=0, le=1)


Index = Annotated[int, Field(ge=0, strict=True)]
Alias = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,31}$")]


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Section(Operation):
    bar: int = Field(ge=1, le=4096)
    bars: int = Field(ge=1, le=128)


class Part(Section):
    op: Literal["part"]
    name: str = Field(min_length=1, max_length=64)
    track: Index | Alias | None = None
    alias: Alias | None = None
    instrument: str | None = None
    pads: list[samplers.Pad] | None = Field(default=None, min_length=1, max_length=16)
    voice: samplers.Voice | None = None
    notes: list[NoteInput] = Field(min_length=1, max_length=256)
    repeat: int = Field(default=1, ge=1, le=32)


class Patch(Section):
    op: Literal["patch"]
    track: Index
    clip: Index
    changes: list[NotePatch] = Field(min_length=1, max_length=128)


class Setting(Operation):
    op: Literal["set"]
    track: Index | Alias | None = None
    field: Literal["tempo", "volume", "pan", "mute", "solo", "name", "color_index"]
    value: bool | int | float | str


class Parameter(Operation):
    index: Index
    name: str
    value: float


class Controls(Operation):
    op: Literal["controls"]
    track: Index | Alias
    device: Index
    parameters: list[Parameter] = Field(min_length=1, max_length=24)


class Effect(Operation):
    op: Literal["effect"]
    track: Index | Alias
    effect: str


class Clone(Operation):
    op: Literal["clone"]
    track: Index
    alias: Alias
    name: str = Field(min_length=1, max_length=64)
    clips: Literal["empty", "all"]
    session_clips: Literal["empty", "all"] | None = None
    member_aliases: dict[Alias, Index] = Field(default_factory=dict)
    automation: Literal["preserve"]


class Send(Operation):
    op: Literal["send"]
    track: Index | Alias
    index: Index
    name: str
    value: float = Field(ge=0, le=1)


Step = Part | Patch | Setting | Controls | Effect | Clone | Send


def section(song, start, count):
    measure = 4 * song["signature_numerator"] / song["signature_denominator"]
    return SimpleNamespace(
        start=(start - 1) * measure,
        end=(start + count - 1) * measure,
        bars=count,
        measure=measure,
    )


def address(b, spec):
    field = spec["field"]
    if field == "tempo":
        path = "live_set master_track mixer_device song_tempo"
    else:
        row = edits.at(b.get("live_set tracks", "name"), spec["track"])
        path = edits.ref(row)
        if field in ("name", "color_index", "solo"):
            if field == "solo":
                require(
                    not any(
                        t["solo"]
                        for collection in ("tracks", "return_tracks")
                        for t in b.get("live_set " + collection, "solo")
                        if t["$id"] != row["$id"]
                    ),
                    "Another track is soloed",
                )
            return path, field, b.get(path, field)[field]
        if field == "send":
            sends = b.get(path + " mixer_device sends", "name")
            send = edits.at(sends, spec["index"])
            require(
                send["name"] == spec["name"],
                "Send name changed. Check inspect_set(track=...)",
            )
            path = edits.ref(send)
        else:
            path += (
                " mixer_device "
                + dict(mute="track_activator", volume="volume", pan="panning")[field]
            )
    p = b.get(path, "name is_enabled automation_state min max value")
    require(
        p["is_enabled"] is True
        and p["automation_state"] == 0
        and p["min"] <= spec["value"] <= p["max"],
        "Unavailable, automated or out-of-range mixer control",
    )
    return edits.ref(p), "value", p["value"]


def setting(item, index):
    k, v = item.field, item.value
    if k in ("mute", "solo"):
        require(type(v) is bool, "Use true or false")
        if k == "mute":
            v = float(not v)
    elif k == "name":
        require(
            isinstance(v, str) and 0 < len(v.strip()) <= 64, "Use a short track name"
        )
    elif k == "color_index":
        require(type(v) is int and 0 <= v <= 69, "Use a palette index from 0 to 69")
    else:
        lo, hi = {"tempo": (20, 999), "volume": (0, 1), "pan": (-1, 1)}[k]
        require(type(v) in (int, float) and lo <= v <= hi, "Invalid raw value")
    return dict(kind="setting", field=k, value=v, track=index)


def expand(b, song, operations, mode):
    tracks = b.get(
        "live_set tracks", "name has_midi_input has_audio_output is_frozen is_foldable"
    )
    aliases = {}
    intervals = {}
    specs = []
    deferred = []
    summary = []
    seen = set()
    # Virtual IDs remain fixed while Live inserts each clone after its source.
    order = list(range(len(tracks)))
    cloned = {}
    for number, item in enumerate(operations, 1):
        try:
            target = item.track
            if isinstance(target, str):
                require(target in aliases, "Unknown alias. Declare a part first.")
                index = aliases[target]
            else:
                index = target
                if index is not None:
                    edits.at(tracks, index)
            out = []
            label = tracks[index]["name"] if isinstance(target, int) else target
            origin = cloned.get(index, index)
            if (
                origin is not None
                and origin < len(tracks)
                and tracks[origin].get("is_frozen") is True
            ):
                require(
                    isinstance(item, (Clone, Setting, Send)),
                    "Frozen track. Unfreeze the copy before editing devices or MIDI.",
                )
            if isinstance(item, Clone):
                require(
                    all(s["kind"] == "clone" for s in specs),
                    "Put all clone operations first",
                )
                require(
                    item.alias not in aliases and item.name.strip(),
                    "Give the clone a unique alias and a name",
                )
                session_mode = item.session_clips or item.clips
                members, slots = track_ops.preflight(b, index, item.clips, session_mode)
                width = len(members)
                source_ids = [r["$id"] for r in members]
                require(
                    not any(s["source_ids"][0] in source_ids[1:] for s in specs),
                    "Clone parent groups before cloning their children",
                )
                position = order.index(index)
                require(
                    order[position : position + width]
                    == list(range(index, index + width)),
                    "Source group changed",
                )
                virtual = len(order)
                aliases[item.alias] = virtual
                for alias, original in item.member_aliases.items():
                    require(
                        alias not in aliases and index < original < index + width,
                        "Use a unique alias and the original index of a child in this group",
                    )
                    aliases[alias] = virtual + original - index
                order[position + width : position + width] = range(
                    virtual, virtual + width
                )
                for j, row_source in enumerate(members):
                    cloned[virtual + j] = index + j
                    if item.clips == "empty" or row_source["is_foldable"]:
                        intervals[virtual + j] = []
                    else:
                        clips = b.get(
                            edits.ref(row_source) + " arrangement_clips", CLIP
                        )
                        intervals[virtual + j] = [
                            (c["start_time"], c["end_time"]) for c in clips
                        ]
                out.append(
                    dict(
                        kind="clone",
                        track=position,
                        source_ids=source_ids,
                        layout_revision=digest(
                            [
                                (
                                    r["$id"],
                                    r["is_frozen"],
                                    r["is_foldable"],
                                    (r.get("group_track") or {}).get("$id"),
                                )
                                for r in members
                            ]
                        ),
                        session_revision=digest(slots),
                        name=item.name,
                        alias=item.alias,
                        clips=item.clips,
                        session_clips=session_mode,
                        automation=item.automation,
                    )
                )
                deferred.append(
                    f"{number}: verify native duplicate, routing and copied devices"
                )
            elif isinstance(item, Part):
                new = index is None
                require(
                    new == bool(item.instrument)
                    and new == bool(item.alias)
                    and item.name.strip(),
                    "Use instrument and alias for a new track or track alone for an existing one",
                )
                require(
                    (item.instrument == "Drum Rack") == bool(item.pads)
                    and (item.instrument == "Simpler") == bool(item.voice),
                    "Supply pads for Drum Rack or voice for Simpler",
                )
                if new:
                    require(item.alias not in aliases, "Duplicate alias")
                    index = len(order)
                    aliases[item.alias] = index
                    order.append(index)
                    label = item.alias
                    deferred.append(f"{number}: load {item.instrument} and verify")
                elif index < len(tracks) or index in cloned:
                    origin = cloned.get(index, index)
                    require(
                        tracks[origin]["has_midi_input"]
                        and tracks[origin]["has_audio_output"],
                        "Need a MIDI instrument track",
                    )
                notes = [n.model_dump() for n in item.notes]
                for r in range(item.repeat):
                    bar = item.bar + r * item.bars
                    span = section(song, bar, item.bars)
                    require(bar + item.bars - 1 <= 4096, "Beyond bar 4096")
                    edits.phrase(notes, span.end - span.start)
                    if index not in intervals:
                        clips = (
                            []
                            if index >= len(tracks)
                            else b.get(
                                edits.ref(tracks[index]) + " arrangement_clips", CLIP
                            )
                        )
                        intervals[index] = [
                            (c["start_time"], c["end_time"]) for c in clips
                        ]
                    require(
                        all(
                            end <= span.start or start >= span.end
                            for start, end in intervals[index]
                        ),
                        "Occupied range. Use patch by note ID or choose an empty range.",
                    )
                    intervals[index].append((span.start, span.end))
                    spec = dict(
                        kind="midi",
                        track=index,
                        name=item.name,
                        notes=notes,
                        bar=bar,
                        bars=item.bars,
                    )
                    if new and r == 0:
                        spec.update(kind="instrument", instrument=item.instrument)
                        if item.voice or item.pads:
                            spec["voices"] = [
                                v.model_dump(exclude_none=True)
                                for v in (item.pads or [item.voice])
                            ]
                        prepared = edits.prepare(b, dict(spec), span)
                        if "files" in prepared:
                            spec["samples_revision"] = digest(prepared["files"])
                    out.append(spec)
            elif isinstance(item, Patch):
                spec = dict(
                    kind="notes",
                    track=index,
                    clip=item.clip,
                    changes=[v.model_dump(exclude_none=True) for v in item.changes],
                    bar=item.bar,
                    bars=item.bars,
                )
                require(
                    index not in intervals,
                    "Patch existing clips before adding more clips to the same track",
                )
                edits.prepare(b, spec, section(song, item.bar, item.bars))
                out.append(spec)
            elif isinstance(item, Send):
                spec = dict(
                    kind="setting",
                    track=index,
                    field="send",
                    index=item.index,
                    name=item.name,
                    value=item.value,
                )
                if index < len(tracks) or index in cloned:
                    address(b, dict(spec, track=cloned.get(index, index)))
                else:
                    deferred.append(f"{number}: validate send after track creation")
                out.append(spec)
            elif isinstance(item, Setting):
                if item.field == "solo":
                    require(
                        not any(s.get("field") == "solo" for s in specs),
                        "Use one persistent solo or listen_preview(solo=[...]) for multiple tracks",
                    )
                require(
                    (item.field == "tempo") == (index is None), "Only tempo omits track"
                )
                require(
                    item.field != "tempo" or mode == "compose",
                    "Tempo changes require compose mode",
                )
                spec = setting(item, index)
                if not isinstance(target, str) or index in cloned:
                    address(b, dict(spec, track=cloned.get(index, index)))
                out.append(spec)
            elif isinstance(item, Effect):
                require(item.effect in edits.EFFECTS, "Unsupported stock effect")
                if isinstance(target, int):
                    require(
                        tracks[index]["has_audio_output"],
                        "Choose a track with audio output",
                    )
                out.append(dict(kind="effect", track=index, effect=item.effect))
                deferred.append(f"{number}: load {item.effect} and verify")
            else:
                for p in item.parameters:
                    spec = dict(
                        kind="parameter",
                        track=index,
                        device=item.device,
                        parameter=p.index,
                        name=p.name,
                        value=p.value,
                    )
                    if not isinstance(target, str) or index in cloned:
                        checked = edits.prepare(
                            b, dict(spec, track=cloned.get(index, index)), None
                        )
                        if (
                            index in cloned
                            and checked["device"]["class_name"] == samplers.SIMPLER
                        ):
                            spec["simpler_source"] = {
                                k: checked["parameter"][k]
                                for k in ("name", "min", "max", "is_quantized", "value")
                            }
                    out.append(spec)
                if isinstance(target, str):
                    deferred.append(
                        f"{number}: validate parameter identity, availability and bounds after loading"
                    )
            for spec in out:
                spec["operation"] = number
                if spec["kind"] in ("setting", "parameter", "notes"):
                    key = (
                        index,
                        spec["kind"],
                        spec.get("field"),
                        spec.get("index"),
                        spec.get("device"),
                        spec.get("parameter"),
                        spec.get("clip"),
                    )
                    require(
                        key not in seen, "Combine edits to the same control or clip"
                    )
                    seen.add(key)
                specs.append(spec)
            require(len(specs) <= 64, "Use at most 64 expanded steps per batch")
            row = dict(op=item.op, track=index, target=label)
            if isinstance(item, Clone):
                row.update(
                    alias=item.alias,
                    tracks=width,
                    frozen=any(m["is_frozen"] for m in members),
                    session_clips=session_mode,
                    occupied_slots=sum(len(q["clips"]) for q in slots),
                    clips=item.clips,
                    name=item.name,
                    source_index=item.track,
                )
            if isinstance(item, Send):
                row.update(name=item.name, value=item.value)
            if isinstance(item, Section):
                row["bars"] = [item.bar, item.bar + item.bars * len(out) - 1]
            summary.append(row)
        except Exception as exc:
            raise CheckFailed(f"Operation {number} before writing: {exc}") from exc
    final = {virtual: i for i, virtual in enumerate(order)}
    for spec in specs:
        if spec["kind"] != "clone" and spec["track"] is not None:
            spec["track"] = final[spec["track"]]
    for row in summary:
        if row["track"] is not None:
            row["track"] = final[row["track"]]
    return specs, summary, {k: final[v] for k, v in aliases.items()}, deferred


def ensure(b, tx, expected):
    s = b.song()
    check_copy(s, b.expected)
    require(
        s["$id"] == tx["song"]
        and str(b.expected) == tx["set"]
        and b.fingerprint(expected_view=tx["view"]) == expected,
        "Set changed. Inspect the working copy before continuing.",
    )


def same(actual, wanted):
    if type(wanted) in (int, float):
        return type(actual) in (int, float) and abs(actual - wanted) < 2e-5
    return actual == wanted


def write_setting(b, step, inverse=False):
    spec = step["spec"]
    path, field, value = address(b, spec)
    old = step["before"]
    expected = step["after"] if inverse else old[2]
    target = old[2] if inverse else spec["value"]
    require([path, field] == old[:2] and same(value, expected), "Control changed")
    if not same(value, target):
        edits.set_value(b, path, target, field)
    p, f, actual = address(b, spec)
    require((p, f) == (path, field) and same(actual, target), "Mixer readback failed")
    return actual


def restore(b, tx):
    ensure(b, tx, tx["state"])
    check_colors(b, tx)
    track_ops.guard_sessions(b, tx)
    for step in reversed(tx["steps"]):
        if step["spec"]["kind"] == "clone":
            ensure(b, tx, step["state"])
            track_ops.remove(b, step)
            ensure(b, tx, step["initial"])
        elif step["spec"]["kind"] == "setting":
            ensure(b, tx, step["state"])
            write_setting(b, step, True)
            ensure(b, tx, step["initial"])
        else:
            edits.restore(b, step)
    return edits.verify_inverse(b, tx)


def resolve(b, tx, choice):
    ensure(b, tx, tx["state"])
    check_colors(b, tx)
    if choice != "keep":
        return restore(b, tx)
    track_ops.guard_sessions(b, tx)


def check_colors(b, tx):
    # The legacy fingerprint excludes colors. Guard even the new tracks
    # before deleting any clips or devices during a batch reversal.
    if "colors" in tx:
        require(
            b.get("live_set tracks", "color_index") == tx["colors"],
            "Track colors changed",
        )


def snapshot(b, tx, spec, song):
    row = dict(
        batch_step=True,
        spec=spec,
        initial=tx["state"],
        song=tx["song"],
        set=tx["set"],
        view=tx["view"],
    )
    if spec["kind"] == "clone":
        row["before"] = track_ops.snapshot(b, spec)
    elif spec["kind"] == "setting":
        row["before"] = list(address(b, spec))
    else:
        span = section(song, spec.get("bar", 1), spec.get("bars", 1))
        if "simpler_source" in spec:
            spec["source_parameter"] = spec["parameter"]
            spec["parameter"] = track_ops.simpler_index(b, spec)
        row["before"] = edits.prepare(b, spec, span)
        if "samples_revision" in spec:
            require(
                digest(row["before"]["files"]) == spec["samples_revision"],
                "Sample changed after validation",
            )
        if spec["kind"] == "notes":
            row["planned"] = note_edits.plan(row["before"], spec["changes"], span)
    return row


def commit_step(b, step):
    spec = step["spec"]
    if spec["kind"] == "clone":
        step["after"] = track_ops.duplicate(b, step)
    elif spec["kind"] == "setting":
        step["after"] = write_setting(b, step)
    else:
        edits.apply(b, step)
        step["after"] = edits.readback(b, step)
    step["state"] = b.fingerprint(expected_view=step["view"])
    out = dict(op=spec["operation"], kind=spec["kind"], track=spec["track"])
    if spec["kind"] == "clone":
        after = step["after"]
        if after["banks"] != step["before"]["source"]["banks"]:
            out["warning"] = (
                "Simpler exposes different optional envelope controls. Shared controls matched. Inspect the new parameter list and audition."
            )
        out.update(
            name=after["name"],
            tracks=len(after["nodes"]),
            session_clips=sum(len(n["session"]["clips"]) for n in after["nodes"]),
            frozen=any(n["frozen"] for n in after["nodes"]),
            alias=spec["alias"],
            clips=len(after["clips"]),
            devices=after["devices"],
            automation=spec["automation"],
        )
    if spec.get("field") == "send":
        out.update(index=spec["index"], name=spec["name"])
    if "owned" in step:
        out["id"] = step["owned"]
    if "clip" in step:
        out.update(clip_id=step["clip"], notes=len(spec["notes"]), bar=spec["bar"])
    if spec["kind"] == "parameter":
        p = step["after"]
        if "source_parameter" in spec:
            out.update(source_index=spec["source_parameter"], index=spec["parameter"])
        out.update(
            name=p["name"],
            value=p["value"],
            display=p.get("$display"),
            automation_state=p["automation_state"],
        )
    if spec["kind"] == "notes":
        out.update(
            clip_id=step["owned"], changed_notes=len(spec["changes"]), bar=spec["bar"]
        )
    if spec["kind"] == "setting":
        out.update(
            field=spec["field"],
            value=not step["after"] if spec["field"] == "mute" else step["after"],
        )
    return out


async def run(
    b, operations, intent, request_id, revision, mode, bar, bars, dry_run, pending
):
    require(
        1 <= len(operations) <= 32 and intent.strip(),
        "Provide 1–32 operations and musical intent",
    )
    require(
        request_id.strip() and len(request_id) <= 80,
        "Use a unique request_id, up to 80 characters",
    )
    ticket = uuid.uuid5(uuid.UUID(b.folder.parent.name), request_id).hex

    def record(suffix):
        return b.folder / (ticket + suffix + ".json")

    request = digest(
        dict(
            operations=[o.model_dump() for o in operations],
            intent=intent,
            mode=mode,
            bar=bar,
            bars=bars,
        )
    )
    if record("-claim").exists():
        claim = json.loads(record("-claim").read_text(encoding="utf8"))
        require(
            claim["request"] == request, "Request ID already used with a different plan"
        )
        if record("-result").exists():
            result = json.loads(record("-result").read_text(encoding="utf8"))
            decision = (
                json.loads(record("-decision").read_text(encoding="utf8"))["decision"]
                if record("-decision").exists()
                else None
            )
            return dict(
                result,
                replayed=True,
                rolled_back=record("-rollback").exists()
                or decision in ("refine", "revert"),
                decided=decision is not None,
                historical=True,
            )
        if record("-failure").exists():
            return json.loads(record("-failure").read_text(encoding="utf8"))
        raise CheckFailed(
            f"Interrupted or in progress: {ticket}. Inspect session and journal. Do not replay."
        )
    require(not pending, "Finish pending audition first")
    s = b.song()
    check_copy(s, b.expected)
    mix = mode == "mix"
    span = (
        Range(
            bar,
            bars,
            s["tempo"],
            (s["signature_numerator"], s["signature_denominator"]),
        )
        if mix
        else None
    )
    view = b.state()["view"]
    state = b.fingerprint(expected_view=view)
    specs, summary, aliases, deferred = expand(b, s, operations, mode)
    stat = b.expected.stat()
    key = digest(
        [
            request,
            [spec.get("samples_revision") for spec in specs],
            [spec.get("session_revision") for spec in specs],
            [spec.get("layout_revision") for spec in specs],
            s["$id"],
            str(b.expected),
            stat.st_size,
            stat.st_mtime_ns,
            state,
            b.get("live_set tracks", "name color_index"),
        ]
    )
    if dry_run:
        return dict(
            dry_run=True,
            revision=key,
            plan=summary,
            aliases=aliases,
            steps=len(specs),
            deferred=deferred,
            captures=2 if mix else 0,
            playback_s=round(2 * span.seconds(span.length), 3) if mix else 0,
        )
    require(revision == key, "Stale revision. Repeat dry_run with the same plan.")
    tx = dict(
        song=s["$id"],
        set=str(b.expected),
        initial=state,
        state=state,
        view=view,
        spec=dict(kind="batch"),
        colors=b.get("live_set tracks", "color_index"),
        steps=[],
    )
    save(
        record("-claim"),
        dict(
            request=request,
            revision=key,
            initial=state,
            intent=intent,
            plan=summary,
            set=str(b.expected),
        ),
    )
    b.mix_cache = b.candidate = None
    outputs = []
    position = "baseline"
    try:
        a = await b.capture(bar, bars, 1, 0) if mix else None
        for i, spec in enumerate(specs):
            position = f"operation {spec['operation']} ({spec['kind']})"
            step = snapshot(b, tx, spec, s)
            ensure(b, tx, tx["state"])
            check_colors(b, tx)
            save(record(f"-before-{i}"), step)
            outputs.append(commit_step(b, step))
            if spec["kind"] == "clone":
                outputs[-1]["track"] = aliases[spec["alias"]]
            tx["steps"].append(step)
            tx["state"] = step["state"]
            if (
                spec["kind"] in ("instrument", "clone")
                or spec.get("field") == "color_index"
            ):
                tx["colors"] = b.get("live_set tracks", "color_index")
        position = "final readback"
        ensure(b, tx, tx["state"])
        check_colors(b, tx)
        track_ops.guard_sessions(b, tx)
        result = dict(
            ticket=ticket,
            mode=mode,
            verified=True,
            aliases=aliases,
            ranges=[row["bars"] for row in summary if "bars" in row],
            changes=outputs,
            captures=2 if mix else 0,
            checkpoint=ticket + "-claim.json",
        )
        if mix:
            position = "comparison"
            take = await b.capture(bar, bars, 1, 0, restore_view=view)
            ensure(b, tx, tx["state"])
            comparison = compare(
                Path(a["directory"]), Path(take["directory"]), matched=True
            )
            pair = dict(
                ticket=ticket,
                intent=intent,
                edit=tx["spec"],
                state=tx["state"],
                bar=bar,
                bars=bars,
                a=a,
                b=take,
                comparison=comparison,
                ready=time.time(),
            )
            result.update(efficient.compact(pair))
        else:
            # Live may open a newly written clip while keeping the previous
            # track selected. The next recorder deletion clears this detail.
            current = b.state()["view"]
            detail = current.get("detail_clip") or {}
            if detail.get("$id") in {
                step["clip"] for step in tx["steps"] if "clip" in step
            } | {
                clip
                for step in tx["steps"]
                if step["spec"]["kind"] == "clone"
                for clip in step["after"]["clips"]
            }:
                b.composed_view = (s["$id"], current, view)
        save(record(""), tx)
    except BaseException as exc:
        with anyio.CancelScope(shield=True):
            try:
                restore(b, tx)
                recovery = "Verified restored. Correct plan and use a new request ID."
            except Exception as conflict:
                recovery = f"Partial or uncertain state. Stop and inspect {ticket} before editing: {conflict}"
            error = dict(
                ticket=ticket,
                verified=False,
                failed=position,
                error=str(exc),
                recovery=recovery,
            )
            save(record("-failure"), error)
        if not isinstance(exc, Exception):
            raise
        return error
    if mix:
        save(record("-pair"), pair)
    save(record("-result"), result)
    return result
