"""Bounded Arrangement edits with durable request identity and inverse checks."""

import uuid
import json
import re
import time
from collections import OrderedDict
from copy import deepcopy
from itertools import islice
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

import anyio
import audio_clips
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

import edits
import samplers
import efficient
import note_edits
import track_ops
import arrange
import handover
import placing
import random
import sounds
import units
from bridge import changes, check_copy, CLIP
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


def note_rows(value):
    """A pitch list in the first cell is a chord. It becomes one note per pitch."""
    if not isinstance(value, (list, tuple)):
        return value
    out = []
    for row in value:
        if (
            isinstance(row, (list, tuple))
            and len(row) == 4
            and isinstance(row[0], (list, tuple))
        ):
            out.extend([pitch, *row[1:]] for pitch in row[0])
        else:
            out.append(row)
    return out


NoteInput = Annotated[
    Note,
    BeforeValidator(
        note_row,
        json_schema_input_type=Note
        | Annotated[list[float | list[int]], Field(min_length=4, max_length=4)],
    ),
]
Notes = Annotated[list[NoteInput], BeforeValidator(note_rows)]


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
# A zero-based index, an alias from this batch or a unique track name.
Target = Index | Annotated[str, Field(min_length=1, max_length=128)]
HITS = {"x": 90, "X": 115, "o": 55}
HITS |= {str(n): round(n * 127 / 9) for n in range(1, 10)}


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Section(Operation):
    bar: int = Field(ge=1, le=4096)
    bars: int = Field(ge=1, le=128)


class Part(Section):
    op: Literal["part"]
    name: str = Field(min_length=1, max_length=64)
    track: Target | None = None
    alias: Alias | None = None
    instrument: str | None = None
    group: Target | None = None
    pads: list[samplers.Pad] | None = Field(default=None, min_length=1, max_length=16)
    voice: samplers.Voice | None = None
    notes: Annotated[Notes, Field(max_length=256)] = Field(default_factory=list)
    grid: dict[str, str] | None = Field(default=None, min_length=1, max_length=32)
    step: float = Field(default=0.25, ge=1 / 24, le=4)
    vary: int = Field(default=0, ge=0, le=30)
    swing: float = Field(default=0, ge=0, le=0.5)
    repeat: int = Field(default=1, ge=1, le=32)


class Patch(Section):
    op: Literal["patch"]
    track: Target
    clip: Index
    changes: list[NotePatch] = Field(min_length=1, max_length=128)


class Setting(Operation):
    op: Literal["set"]
    track: Target | None = None
    field: Literal["tempo", "volume", "pan", "mute", "solo", "name", "color_index"]
    value: bool | int | float | str


class Retire(Operation):
    op: Literal["retire"]
    track: Target


class Parameter(Operation):
    index: Index | None = None
    name: str
    value: float | None = None
    display: str | None = None


class Controls(Operation):
    op: Literal["controls"]
    track: Target
    device: Index
    parameters: list[Parameter] = Field(min_length=1, max_length=24)


class Effect(Operation):
    op: Literal["effect"]
    track: Target
    effect: str
    sidechain: Target | None = None
    tap: str = "Post FX"


class Clone(Operation):
    op: Literal["clone"]
    track: Target
    alias: Alias
    name: str = Field(min_length=1, max_length=64)
    clips: Literal["empty", "all"]
    session_clips: Literal["empty", "all"] | None = None
    member_aliases: dict[Alias, Index] = Field(default_factory=dict)
    automation: Literal["preserve"]


class Send(Operation):
    op: Literal["send"]
    track: Target
    index: Index
    name: str
    value: Annotated[float, Field(ge=0, le=1)] | str


class Copy(Section):
    op: Literal["copy"]
    to_bar: int = Field(ge=1, le=4096)
    times: int = Field(default=1, ge=1, le=16)
    tracks: list[Target] | None = Field(default=None, min_length=1, max_length=64)
    crossing: Literal["refuse", "skip"] = "refuse"


class Clear(Section):
    op: Literal["clear"]
    track: Target
    crossing: Literal["refuse", "skip"] = "refuse"


class Hits(Section):
    op: Literal["hits"]
    track: Target
    grid: str = Field(min_length=1, max_length=1024)
    step: float = Field(default=0.25, ge=1 / 24, le=4)
    clip: Index | None = None
    path: str | None = None
    gain: float | None = Field(default=None, ge=0, le=1)
    length: float | None = Field(default=None, gt=0, le=64)


class Swap(Operation):
    op: Literal["swap"]
    track: Alias
    sound: sounds.Sound


Step = Annotated[
    Part
    | Patch
    | Setting
    | Retire
    | Controls
    | Effect
    | Clone
    | Send
    | Copy
    | Clear
    | Hits
    | Swap,
    # Judge an operation by its own kind only, so one slip gives one error.
    Field(discriminator="op"),
]


def grid_notes(grid, step, length, vary=0, swing=0):
    """Expand drum-style step rows. A row shorter than the clip repeats.

    vary moves each velocity by up to that much. It is fixed by pitch and step,
    so the same grid always sounds the same. swing delays every second step.
    """
    notes = []
    for key, text in grid.items():
        require(
            re.fullmatch(r"\d{1,3}", key) and int(key) <= 127,
            f"Grid rows are MIDI notes 0-127, got '{key}'",
        )
        cells = [c for c in text if c not in " |"]
        require(
            cells and set(cells) <= {*HITS, ".", "-"},
            "Grid cells are 1 (soft) to 9 (hardest), x (90), X (115), o (55) and . for a rest",
        )
        for i in range(int(length / step + 1e-6)):
            hit = HITS.get(cells[i % len(cells)])
            if hit:
                late = swing * step * (i % 2)
                if vary:
                    shift = random.Random(f"{int(key)}:{i}").randint(-vary, vary)
                    hit = min(127, max(1, hit + shift))
                notes.append(
                    dict(
                        pitch=int(key),
                        velocity=hit,
                        start_time=round(i * step + late, 6),
                        duration=round(step * 0.95 - late, 6),
                    )
                )
    require(notes, "The grid has no hits")
    return notes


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
    if "display" in spec and "value" not in spec:
        spec["value"] = units.resolve(b, edits.ref(p), p, spec["display"])
    edits.usable(p, spec["value"], p["name"])
    return edits.ref(p), "value", p["value"]


def setting(item, index):
    k, v = item.field, item.value
    if k in ("volume", "pan") and isinstance(v, str):
        return dict(kind="setting", field=k, display=v, track=index)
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


def resolve_parameter(b, spec, track=None):
    """Fill in an index from a unique name, and a raw value from a display."""
    if spec["parameter"] is not None and "value" in spec:
        return
    index = spec["track"] if track is None else track
    rows = edits.parameters(b, index, spec["device"])["parameters"]
    if spec["parameter"] is None:
        spec["parameter"] = edits.named(rows, spec["name"])
        spec["name"] = rows[spec["parameter"]]["name"]
    row = edits.at(rows, spec["parameter"])
    edits.identify(row, spec["name"])
    if "value" not in spec:
        spec["value"] = units.resolve(b, edits.ref(row), row, spec["display"])


def plan_clear(b, song, item, index, tracks, order, intervals, gone, stores, specs):
    """Move a section's clips to a muted (old) track, reusing one that has room."""
    span = section(song, item.bar, item.bars)
    row = tracks[index]
    require(row["is_foldable"] is not True, "That is a group. Clear its child tracks")
    require(
        not any(
            s["track"] == index and s["kind"] in ("notes", "midi", "copy", "hits")
            for s in specs
        ),
        "Clear a track before writing to it in the same batch",
    )
    clips = [
        c
        for c in b.get(edits.ref(row) + " arrangement_clips", CLIP)
        if c["$id"] not in gone.get(index, ())
    ]
    found, cut = arrange.inside(clips, span, row["name"], span.measure)
    require(
        not cut or item.crossing == "skip",
        f"{len(cut)} clips cross the section edge: {', '.join(cut[:12])}"
        '. Change the bars or set crossing="skip" to leave these in place',
    )
    require(found, f"{row['name']} has nothing to clear there")
    gone.setdefault(index, set()).update(c["$id"] for c in found)
    intervals[index] = [
        (c["start_time"], c["end_time"]) for c in clips if c not in found
    ]
    # Two sections of one track never overlap, so one (old) track holds both,
    # unless it was there before and still has older clips in these bars.
    store = stores.get(index)
    new = False
    if store is None or not arrange.free(intervals[store], arrange.spans(found)):
        store = placing.spot(b, tracks, index, found, stores.values(), intervals)
        if store is None:
            new, store = True, len(order)
            order.append(store)
            intervals[store] = []
        stores[index] = store
    intervals[store].extend(arrange.spans(found))
    return dict(
        kind="clear",
        track=index,
        sources=[
            dict(id=c["$id"], start=c["start_time"], end=c["end_time"]) for c in found
        ],
        store=order.index(store),
        new=new,
        name=tracks[store]["name"]
        if store < len(tracks)
        else placing.store_name(row["name"]),
    ), cut


def plan_hits(b, song, item, index, tracks, intervals, specs):
    require(
        tracks[index]["is_foldable"] is not True
        and tracks[index]["has_midi_input"] is False,
        "Choose an audio track. Use part with a grid for MIDI",
    )
    require(
        not any(s.get("field") == "tempo" for s in specs),
        "Set the tempo in an earlier batch, then place audio hits",
    )
    require(item.clip is None or item.path is None, "Give either clip or path")
    span = section(song, item.bar, item.bars)
    clips = b.get(edits.ref(tracks[index]) + " arrangement_clips", CLIP)
    spec = dict(
        kind="hits",
        track=index,
        starts=placing.starts(item.grid, item.step, span),
        end=span.end,
        **{
            k: getattr(item, k)
            for k in ("gain", "length")
            if getattr(item, k) is not None
        },
    )
    if item.path:
        spec["file"] = audio_clips.source(item.path)
        spec["path"] = item.path
        natural = spec["file"]["seconds"] * song["tempo"] / 60
        name = Path(item.path).stem
    else:
        clip = (
            placing.usual(b, clips) if item.clip is None else edits.at(clips, item.clip)
        )
        spec["model"] = clip["$id"]
        natural = clip["end_time"] - clip["start_time"]
        name = clip["name"]
    natural = min(natural, item.length or natural)
    held = intervals.setdefault(
        index, [(c["start_time"], c["end_time"]) for c in clips]
    )
    taken = [
        (at, at + n)
        for at, n in zip(
            spec["starts"], placing.lengths(spec["starts"], natural, span.end)
        )
    ]
    for left, right in taken:
        require(
            all(end <= left + 1e-6 or start >= right - 1e-6 for start, end in held),
            f"{tracks[index]['name']} already has a clip around bar "
            f"{left / span.measure + 1:g}. Clear the section first",
        )
    held.extend(taken)
    return spec, name


def plan_copy(b, song, item, tracks, aliases, intervals, gone):
    """One step per track. Every destination must be empty before anything is written."""
    span = section(song, item.bar, item.bars)
    chosen = []
    for t in item.tracks or range(len(tracks)):
        require(
            not isinstance(t, str) or t not in aliases,
            f"'{t}' is new in this batch. Copy sections from existing tracks",
        )
        i = edits.named(tracks, t, "track") if isinstance(t, str) else t
        edits.at(tracks, i)
        require(i not in chosen, f"Track {i} is listed twice")
        chosen.append(i)
    require(
        item.to_bar + item.times * item.bars - 1 <= 4096, "The copies end past bar 4096"
    )
    shifts = [
        (item.to_bar - item.bar + n * item.bars) * span.measure
        for n in range(item.times)
    ]
    out, cut = [], []
    for i in chosen:
        row = tracks[i]
        if row["is_foldable"] is True:
            require(not item.tracks, f"{row['name']} is a group. List its child tracks")
            continue
        clips = [
            c
            for c in b.get(edits.ref(row) + " arrangement_clips", CLIP)
            if c["$id"] not in gone.get(i, ())
        ]
        found, crossing = arrange.inside(clips, span, row["name"], span.measure)
        cut.extend(crossing)
        if not found:
            require(
                crossing or not item.tracks,
                f"{row['name']} has no clips in that section",
            )
            continue
        held = intervals.setdefault(
            i, [(c["start_time"], c["end_time"]) for c in clips]
        )
        for shift in shifts:
            for c in found:
                left, right = c["start_time"] + shift, c["end_time"] + shift
                require(
                    all(
                        end <= left + 1e-6 or start >= right - 1e-6
                        for start, end in held
                    ),
                    f"{row['name']} already has a clip around bar "
                    f"{left / span.measure + 1:g}. Choose empty bars"
                    + ("" if item.tracks else " or list the tracks to copy"),
                )
                held.append((left, right))
        out.append(
            dict(
                kind="copy",
                track=i,
                sources=[
                    dict(id=c["$id"], start=c["start_time"], end=c["end_time"])
                    for c in found
                ],
                shifts=shifts,
            )
        )
    # Name them all at once, so one retry is enough.
    require(
        not cut or item.crossing == "skip",
        f"{len(cut)} clips cross the section edge: {', '.join(cut[:12])}"
        + (", ..." if len(cut) > 12 else "")
        + '. Change the bars, limit tracks, or set crossing="skip" to leave these out',
    )
    require(out, "No clips in that section")
    return out, cut


def expand(b, song, operations, mode):
    tracks = b.get(
        "live_set tracks", "name has_midi_input has_audio_output is_frozen is_foldable"
    )
    aliases = {}
    intervals = {}
    specs = []
    places = []  # each step's track position at the moment it runs
    deferred = []
    summary = []
    seen = set()
    # Virtual IDs remain fixed while Live inserts each clone after its source.
    order = list(range(len(tracks)))
    cloned = {}
    swapped = set()
    gone = {}  # clips each track loses in this batch
    stores = {}
    for number, item in enumerate(operations, 1):
        try:
            target = getattr(item, "track", None)
            if isinstance(target, str) and target not in aliases:
                target = edits.named(tracks, target, "track or earlier alias")
            if isinstance(target, str):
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
                    isinstance(item, (Clone, Setting, Send, Retire)),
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
                    new or item.group is None, "Live cannot move a track to a group"
                )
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
                    parent, place = None, len(order)
                    if item.group is not None:
                        parent, sibling = track_ops.inside(b, tracks, item.group)
                        place = order.index(sibling)
                    order.insert(place, index)
                    label = item.alias
                    deferred.append(f"{number}: load {item.instrument} and verify")
                elif index < len(tracks) or index in cloned:
                    origin = cloned.get(index, index)
                    require(
                        tracks[origin]["has_midi_input"]
                        and tracks[origin]["has_audio_output"],
                        "Need a MIDI instrument track",
                    )
                measure = section(song, 1, 1).measure
                notes = [n.model_dump() for n in item.notes]
                if item.grid:
                    notes += grid_notes(
                        item.grid,
                        item.step,
                        item.bars * measure,
                        item.vary,
                        item.swing,
                    )
                require(notes, "Supply notes or a grid")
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
                        if parent:
                            spec.update(group=parent, at=place)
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
                    **{
                        "display"
                        if isinstance(item.value, str)
                        else "value": item.value
                    },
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
                    item.field != "tempo" or index is None,
                    "Tempo belongs to the whole song. Leave out track",
                )
                require(
                    item.field == "tempo" or index is not None,
                    f"Give the track whose {item.field} to set",
                )
                require(
                    item.field != "tempo" or mode == "compose",
                    "Tempo changes require compose mode",
                )
                spec = setting(item, index)
                if not isinstance(target, str) or index in cloned:
                    address(b, dict(spec, track=cloned.get(index, index)))
                out.append(spec)
            elif isinstance(item, Retire):
                require(isinstance(target, int), "Retire tracks the song already has")
                require(
                    not label.startswith(handover.OLD), f"{label} is already retired"
                )
                handover.check_retire(b, index)
                for field, new in (
                    ("mute", True),
                    ("color_index", handover.GREY),
                    ("name", (handover.OLD + label)[:64]),
                ):
                    spec = setting(
                        Setting(op="set", track=index, field=field, value=new), index
                    )
                    address(b, spec)
                    out.append(spec)
            elif isinstance(item, Effect):
                require(item.effect in edits.EFFECTS, "Unsupported stock effect")
                if isinstance(target, int):
                    require(
                        tracks[index]["has_audio_output"],
                        "Choose a track with audio output",
                    )
                out.append(dict(kind="effect", track=index, effect=item.effect))
                if item.sidechain is not None:
                    require(
                        item.effect == "Compressor", "Only Compressor takes a sidechain"
                    )
                    source = item.sidechain
                    if isinstance(source, str):
                        source = (
                            aliases[source]
                            if source in aliases
                            else edits.named(tracks, source, "trigger track")
                        )
                    else:
                        edits.at(tracks, source)
                    require(source != index, "A track cannot duck itself")
                    out[-1].update(source=order.index(source), tap=item.tap)
                deferred.append(f"{number}: load {item.effect} and verify")
            elif isinstance(item, Copy):
                out, cut = plan_copy(b, song, item, tracks, aliases, intervals, gone)
            elif isinstance(item, Clear):
                require(isinstance(target, int), "Clear tracks the song already has")
                spec, cut = plan_clear(
                    b,
                    song,
                    item,
                    index,
                    tracks,
                    order,
                    intervals,
                    gone,
                    stores,
                    specs,
                )
                out.append(spec)
            elif isinstance(item, Hits):
                require(isinstance(target, int), "Place hits on an existing track")
                spec, sound = plan_hits(b, song, item, index, tracks, intervals, specs)
                out.append(spec)
            elif isinstance(item, Swap):
                require(
                    index in cloned
                    and index not in swapped
                    and not any(
                        s["track"] == index and s["kind"] in ("parameter", "effect")
                        for s in specs
                    ),
                    "Swap the sound of a fresh clone from this batch, before its controls",
                )
                require(
                    tracks[cloned[index]]["has_midi_input"]
                    and tracks[cloned[index]]["is_foldable"] is not True,
                    "Only a MIDI track has an instrument to swap",
                )
                swapped.add(index)
                sounds.check(item.sound)
                out.append(
                    dict(
                        kind="swap",
                        track=index,
                        clone=index,
                        sound=item.sound.model_dump(exclude_none=True),
                    )
                )
                deferred.append(f"{number}: load {item.sound.name} and verify")
            else:
                for p in item.parameters:
                    spec = dict(
                        kind="parameter",
                        track=index,
                        device=item.device,
                        parameter=p.index,
                        name=p.name,
                        batched=True,
                    )
                    require(
                        (p.value is None) != (p.display is None),
                        f"Give {p.name} a raw value or a display",
                    )
                    if p.value is None:
                        spec["display"] = p.display
                    else:
                        spec["value"] = p.value
                    if index in swapped:
                        deferred.append(f"{number}: check {p.name} on the new sound")
                    elif (
                        index in cloned
                        or index < len(tracks)
                        and not any(
                            s["kind"] == "effect" and s["track"] == index for s in specs
                        )
                    ):
                        resolve_parameter(b, spec, cloned.get(index, index))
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
                    elif index < len(tracks):
                        deferred.append(
                            f"{number}: check {p.name} after the new effect"
                        )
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
                        spec.get("parameter", 0)
                        if spec.get("parameter", 0) is not None
                        else spec["name"].casefold(),
                        spec.get("clip"),
                    )
                    require(
                        key not in seen, "Combine edits to the same control or clip"
                    )
                    seen.add(key)
                specs.append(spec)
                v = spec["track"]
                places.append(
                    v if spec["kind"] == "clone" or v is None else order.index(v)
                )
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
            if isinstance(item, Copy):
                last = item.to_bar + item.times * item.bars - 1
                row = dict(
                    op="copy",
                    tracks=[s["track"] for s in out],
                    clips=sum(len(s["sources"]) * len(s["shifts"]) for s in out),
                    bars=[item.to_bar, last],
                    note="Clip envelopes are copied. Track automation is not.",
                )
                if cut:
                    row["left_out"] = cut
            elif isinstance(item, Clear):
                row.update(
                    bars=[item.bar, item.bar + item.bars - 1],
                    clips=len(spec["sources"]),
                    moved_to=spec["name"],
                )
                if cut:
                    row["left_out"] = cut
            elif isinstance(item, Hits):
                row.update(
                    bars=[item.bar, item.bar + item.bars - 1],
                    hits=len(spec["starts"]),
                    sound=sound,
                )
            elif isinstance(item, Section):
                row["bars"] = [item.bar, item.bar + item.bars * len(out) - 1]
            summary.append(row)
        except Exception as exc:
            raise CheckFailed(f"Operation {number} before writing: {exc}") from exc
    final = {virtual: i for i, virtual in enumerate(order)}
    for spec, place in zip(specs, places, strict=True):
        spec["track"] = place
    for row in summary:
        if "tracks" in row and row["op"] == "copy":
            row["tracks"] = [final[t] for t in row["tracks"]]
        elif row["track"] is not None:
            row["track"] = final[row["track"]]
    return specs, summary, {k: final[v] for k, v in aliases.items()}, deferred


def ensure(b, tx, expected):
    s = b.song()
    check_copy(s, b.expected)
    require(
        s["$id"] == tx["song"] and str(b.expected) == tx["set"],
        "A different Set is open. Reopen the working copy before continuing.",
    )
    now = b.fingerprint(expected_view=tx["view"])
    require(
        now == expected,
        "Set changed. Inspect the working copy before continuing."
        + b.explain(expected, now),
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


AUTO_NAME = re.compile(r"^\d+-")
ROUTES = (
    "input_routing_type",
    "input_routing_channel",
    "output_routing_type",
    "output_routing_channel",
)


def only_planned(before, after, steps):
    """Compare two scans of the Set. Anything the steps do not account for is a conflict.

    Each step has already read back its own object. This covers everything else.
    """
    before, after = deepcopy(before), deepcopy(after)
    kinds = {s["spec"]["kind"] for s in steps}
    fields = {s["spec"].get("field") for s in steps}
    inserted = "clone" in kinds or any("at" in s["spec"] for s in steps)
    new = {i for s in steps for i in s.get("owned_ids", [])}
    new |= {s["owned"] for s in steps if s["spec"]["kind"] == "instrument"}
    after["tracks"] = [t for t in after["tracks"] if t["$id"] not in new]
    require(
        [t["$id"] for t in before["tracks"]] == [t["$id"] for t in after["tracks"]],
        "Tracks were added, removed or moved during the batch",
    )
    if "tempo" in fields:
        for state in (before, after):
            state["song"].pop("tempo", None)
            # Unwarped audio changes its length in beats with the tempo.
            for t in state["tracks"]:
                for c in t["clips"]:
                    if c["is_midi_clip"] is not True:
                        c.pop("start_time", None)
                        c.pop("end_time", None)
    # A rename or an inserted track changes the text of routes that mention it.
    # Live also renumbers tracks still carrying a default name like "4-Audio".
    if inserted or "name" in fields:
        for state in (before, after):
            for t in state["tracks"] + state["returns"]:
                for k in ROUTES:
                    t.pop(k, None)
    untitled = {t["$id"] for t in before["tracks"] if AUTO_NAME.match(t["name"])}
    if inserted:
        for state in (before, after):
            for t in state["tracks"]:
                t["name"] = AUTO_NAME.sub("", t["name"])
    pairs = {t["$id"]: (t, u) for t, u in zip(before["tracks"], after["tracks"])}
    for step in steps:
        spec, old = step["spec"], step["before"]
        kind = spec["kind"]
        owner = step.get("target")
        if owner not in pairs:
            continue
        x, y = pairs[owner]
        if kind == "setting":
            key = dict(pan="panning", send="sends").get(spec["field"], spec["field"])
            x.pop(key, None)
            y.pop(key, None)
        elif kind == "parameter":
            # One control can change the availability of others on its device.
            for t in (x, y):
                for d in t["devices"]:
                    if d["$id"] == old["device"]["$id"]:
                        d.pop("parameters", None)
                        d.pop("is_active", None)
        elif kind == "effect":
            y["devices"] = [d for d in y["devices"] if d["$id"] != step["owned"]]
        elif kind == "notes":
            for t in (x, y):
                for c in t["clips"]:
                    if c["$id"] == step["owned"]:
                        c.pop("notes", None)
        elif kind == "clear":
            left = {old for old, _ in step["moved"]}
            x["clips"] = [c for c in x["clips"] if c["$id"] not in left]
            if step["store"] in pairs:
                kept = pairs[step["store"]][1]
                mine = set(step["owned_clips"])
                kept["clips"] = [c for c in kept["clips"] if c["$id"] not in mine]
        elif kind in ("midi", "copy", "hits"):
            mine = step.get("owned_clips") or [step["clip"]]
            y["clips"] = [c for c in y["clips"] if c["$id"] not in mine]
            if owner in untitled:  # the first clip can name the track
                x.pop("name", None)
                y.pop("name", None)
    for key in ("song", "returns", "main"):
        require(before[key] == after[key], f"{key} changed during the batch")
    for t, u in pairs.values():
        require(
            t == u,
            f"{t.get('name', 'A track')} changed outside the plan: "
            + "; ".join(islice(changes(t, u), 3)),
        )


def restore(b, tx):
    if "state" in tx:
        ensure(b, tx, tx["state"])
    check_colors(b, tx)
    track_ops.guard_sessions(b, tx)
    returned = {}
    for step in reversed(tx["steps"]):
        # Tickets written by earlier versions also carry a scan per step.
        kind, scanned = step["spec"]["kind"], "state" in step
        if kind == "swap":
            continue  # it only ever touches a clone, which goes as a whole
        if kind == "clear":
            placing.put_back(b, step, returned)
            continue
        if kind not in ("clone", "setting", "copy", "hits"):
            edits.restore(b, step)
            continue
        if scanned:
            ensure(b, tx, step["state"])
        if kind == "clone":
            track_ops.remove(b, step)
        elif kind in ("copy", "hits"):
            arrange.remove(b, step)
        else:
            write_setting(b, step, True)
        if scanned:
            ensure(b, tx, step["initial"])
    if not returned:
        return edits.verify_inverse(b, tx)
    return verify_returned(b, tx, returned)


def verify_returned(b, tx, returned):
    """As verify_inverse, for clips that came home under a new ID.

    put_back has compared each one with the clip it replaces. Here it stands in
    for that clip's own record, so the rest of the Set must match exactly.
    """
    records = {c["$id"]: c for s in tx["steps"] if "records" in s for c in s["records"]}
    view = deepcopy(tx["view"])
    detail = view.get("detail_clip") or {}
    for new, old in returned.items():
        if detail.get("$id") == old:
            detail["$id"] = new
    b.standins = {new: records[old] for new, old in returned.items()}
    try:
        result = edits.verify_inverse(b, dict(tx, live_view=view))
    finally:
        b.standins = {}
    return dict(
        result,
        note="Live renumbered the returned clips, so changes made before this one can no longer be rolled back automatically.",
    )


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


def planned_colors(b, tx):
    """Current colors, after confirming only new or recolored tracks differ."""
    now = b.get("live_set tracks", "color_index")
    free = {i for s in tx["steps"] for i in s.get("owned_ids", [])}
    free |= {s["owned"] for s in tx["steps"] if s["spec"]["kind"] == "instrument"} | {
        s.get("target") for s in tx["steps"] if s["spec"].get("field") == "color_index"
    }
    # On a second pass (recovery after the final check) the list already has them.
    before = [c for c in tx["colors"] if c["$id"] not in free]
    require([c for c in now if c["$id"] not in free] == before, "Track colors changed")
    return now


def snapshot(b, tx, spec, song):
    row = dict(
        batch_step=True,
        spec=spec,
        song=tx["song"],
        set=tx["set"],
        view=tx["view"],
    )
    if spec["track"] is not None:
        tracks = b.get("live_set tracks", "name")
        if spec["track"] < len(tracks):
            row["target"] = tracks[spec["track"]]["$id"]
    if spec["kind"] == "parameter":
        resolve_parameter(b, spec)
    if spec["kind"] == "clone":
        row["before"] = track_ops.snapshot(b, spec)
    elif spec["kind"] == "copy":
        row["before"] = arrange.snapshot(b, spec)
    elif spec["kind"] == "clear":
        row["before"] = placing.snapshot_clear(b, spec)
    elif spec["kind"] == "swap":
        row["before"] = sounds.snapshot(b, spec)
    elif spec["kind"] == "hits":
        moved = {
            old: new
            for s in tx["steps"]
            if s["spec"]["kind"] == "clear"
            for old, new in s["moved"]
        }
        if "model" in spec:
            # A clear earlier in this batch may have moved the clip to copy.
            spec["model"] = moved.get(spec["model"], spec["model"])
        track = edits.at(tracks, spec["track"])
        row["before"] = dict(track=track, clips=arrange.read(b, track["$id"]))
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
    elif spec["kind"] == "copy":
        step["after"] = arrange.duplicate(b, step)
    elif spec["kind"] == "clear":
        step["after"] = placing.clear(b, step)
    elif spec["kind"] == "hits":
        step["after"] = placing.hit(b, step)
    elif spec["kind"] == "swap":
        pass  # loaded and read back already, as Live's browser needs waiting for
    else:
        edits.apply(b, step)
        step["after"] = edits.readback(b, step)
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
    if "source" in spec:
        out["sidechain"] = step["after"]["sidechain"]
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
    if spec["kind"] in ("copy", "hits"):
        out["clips"] = len(step["after"])
    if spec["kind"] == "clear":
        out.update(clips=len(step["moved"]), moved_to=spec["name"])
    if spec["kind"] == "swap":
        out.update(sound=step["after"]["name"], device=step["after"]["device"])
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


RESTORED = "Verified restored."


def receipt(b, request_id):
    """Where a request keeps its records, one file per suffix."""
    ticket = uuid.uuid5(uuid.UUID(b.folder.parent.name), request_id).hex
    return ticket, lambda suffix: b.folder / (ticket + suffix + ".json")


def undone(b, request_id):
    """Whether a request was submitted and none of it is in the Set any more."""
    _, record = receipt(b, request_id)
    if record("-failure").exists():
        failed = json.loads(record("-failure").read_text(encoding="utf8"))
        return failed["recovery"].startswith(RESTORED)
    return record("-rollback").exists()


async def run(
    b,
    operations,
    intent,
    request_id,
    revision,
    mode,
    bar,
    bars,
    dry_run,
    pending,
    apply=False,
):
    require(
        request_id.strip() and len(request_id) <= 80,
        "Use a unique request_id, up to 80 characters",
    )
    ticket, record = receipt(b, request_id)
    plans = getattr(b, "plans", None)
    if plans is None:
        plans = b.plans = OrderedDict()
    if operations is None:
        # The checked plan is still held. Only its revision has to come back.
        if ticket not in plans:
            require(
                not record("-claim").exists(),
                f"Already submitted as {ticket}. Resend the plan to read its result",
            )
            require(
                False, "No held plan for this request_id. Resend operations and intent"
            )
        held = plans[ticket]
        require(
            revision == held["revision"] or not (revision or apply),
            "Stale revision. Repeat dry_run with the same plan.",
        )
        operations, intent = held["operations"], held["intent"]
        mode, bar, bars = held["mode"], held["bar"], held["bars"]
        dry_run = dry_run and not revision
    if apply:
        dry_run = False
    require(
        1 <= len(operations) <= 32 and intent.strip(),
        "Provide 1–32 operations and musical intent",
    )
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
    specs, summary, aliases, deferred = expand(b, s, operations, mode)
    # Taken last, so nothing can change between this scan and the first write.
    scan = b.scan(expected_view=view)
    state = digest(scan)
    b.remember(state, scan)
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
        plans[ticket] = dict(
            operations=operations,
            intent=intent,
            mode=mode,
            bar=bar,
            bars=bars,
            revision=key,
        )
        plans.move_to_end(ticket)
        while len(plans) > 8:
            plans.popitem(last=False)
        return dict(
            dry_run=True,
            revision=key,
            plan=summary,
            aliases=aliases,
            steps=len(specs),
            deferred=deferred,
            captures=2 if mix else 0,
            playback_s=round(2 * span.seconds(span.length), 3) if mix else 0,
            next_step="To write this, call again with request_id and revision only.",
        )
    require(
        revision == key or (apply and revision is None),
        "Stale revision. Repeat dry_run with the same plan.",
    )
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
        if mix:
            ensure(b, tx, state)
            check_colors(b, tx)
        for i, spec in enumerate(specs):
            position = f"operation {spec['operation']} ({spec['kind']})"
            step = snapshot(b, tx, spec, s)
            require(b.song()["$id"] == tx["song"], "Set changed")
            if spec["kind"] == "clear":
                moving = {s["id"] for s in spec["sources"]}
                step["records"] = [
                    c for t in scan["tracks"] for c in t["clips"] if c["$id"] in moving
                ]
            save(record(f"-before-{i}"), step)
            if spec["kind"] == "swap":
                await sounds.load(b, tx, step)
            outputs.append(commit_step(b, step))
            if spec["kind"] == "clone":
                outputs[-1]["track"] = aliases[spec["alias"]]
            tx["steps"].append(step)
        position = "final readback"
        now = b.scan(expected_view=view)
        only_planned(scan, now, tx["steps"])
        tx["state"] = digest(now)
        b.remember(tx["state"], now)
        tx["colors"] = planned_colors(b, tx)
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
        if skipped := [name for row in summary for name in row.get("left_out", [])]:
            result["left_out"] = skipped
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
            } | {clip for step in tx["steps"] for clip in step.get("owned_clips", [])}:
                b.composed_view = (s["$id"], current, view)
        save(record(""), tx)
    except BaseException as exc:
        with anyio.CancelScope(shield=True):
            try:
                if position != "comparison":
                    # Reverse only if completed steps explain everything on
                    # screen. A half-written step or a human edit stops here.
                    now = b.scan(expected_view=view)
                    only_planned(scan, now, tx["steps"])
                    tx["state"] = digest(now)
                    tx["colors"] = planned_colors(b, tx)
                restore(b, tx)
                recovery = f"{RESTORED} Correct plan and use a new request ID."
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
