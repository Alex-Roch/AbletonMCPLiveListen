"""Give a cloned track another instrument, and hear one part on several sounds.

The clone keeps the clips, group, sends, effects and fader of the original, so
only the sound differs. Every option plays at the loudness of the song's own
instrument. Nothing stays in the Set until one of them is chosen.
"""

import itertools
import json
import math
import uuid
from pathlib import Path
from typing import Literal

import anyio
from pydantic import BaseModel, ConfigDict, Field

import edits
import measure
import presets
import retention
import serum_rack
import units
from bridge import check_copy, CLIP
from listening import CheckFailed, require, save
from MCP_Server import extended_tools as upstream

QUIET = -60  # LUFS. Below this an option did not really play
LETTERS = "BCD"


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    name: str
    value: float | None = None
    display: str | None = None


class Sound(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["stock", "live", "serum"] = "stock"
    name: str = Field(min_length=1, max_length=128)
    key: str | None = None


class Option(Sound):
    controls: list[Control] = Field(default_factory=list, max_length=16)


def check(sound):
    if sound.source == "stock":
        require(
            sound.name in edits.INSTRUMENTS and sound.key is None,
            f"Choose a stock instrument: {', '.join(edits.INSTRUMENTS)}",
        )
    else:
        require(sound.key, "Give the exact name and key from preset_search")


def chain(b, track):
    return b.get(f"id {track} devices", "name class_name type")


def instrument(devices):
    """Position of the one instrument on a track."""

    def kind(d):
        return d["type"].get("value") if isinstance(d["type"], dict) else d["type"]

    hits = [i for i, d in enumerate(devices) if kind(d) == 1]
    require(len(hits) == 1, "Choose a MIDI track with one instrument")
    return hits[0]


def snapshot(b, spec):
    track = edits.at(b.get("live_set tracks", "name"), spec["track"])
    devices = chain(b, track["$id"])
    return dict(track=track, devices=devices, at=instrument(devices))


async def load(b, tx, step):
    """Replace the instrument of a clone this batch made. Undoing removes the clone."""
    import track_ops

    spec, before = step["spec"], step["before"]
    track, at, sound = before["track"]["$id"], before["at"], spec["sound"]
    (clone,) = [
        s
        for s in tx["steps"]
        if s["spec"]["kind"] == "clone" and s["owned_ids"] == [track]
    ]
    try:
        check_copy(b.song(), b.expected)
        entry = None
        if sound["source"] == "serum":
            entry = presets.serum_info(sound["key"], b.expected.parent)
            require(entry["name"] == sound["name"], "Check Serum preset name")
            entry = await serum_rack.prepare(
                b, presets.serum_path(sound["key"], b.expected.parent), entry
            )
            item = await serum_rack.resolve(b, entry)
        elif sound["source"] == "live":
            _, item = await presets.exact(b, sound["name"], sound["key"])
        with anyio.CancelScope(shield=True):
            with upstream.playhead_put_back(), upstream.arms_put_back():
                require(
                    b.get(f"live_set tracks {spec['track']}", "name")["$id"] == track
                    and chain(b, track) == before["devices"],
                    "The clone changed",
                )
                if sound["source"] == "stock":
                    edits.call(b, f"id {track}", "delete_device", at)
                    upstream.insert_devices(f"id {track}", [[sound["name"]]])
                else:
                    # Live replaces the instrument in place and leaves the effects.
                    await b.tool("browser_load", track=spec["track"], item=item)
                now = chain(b, track)
                require(
                    len(now) == len(before["devices"])
                    and instrument(now) == at
                    and now[at]["$id"] != before["devices"][at]["$id"]
                    and [d["$id"] for i, d in enumerate(now) if i != at]
                    == [d["$id"] for i, d in enumerate(before["devices"]) if i != at],
                    f"Live did not swap in {sound['name']} alone",
                )
                if entry:
                    serum_rack.verify(b, now[at], entry)
                elif sound["source"] == "stock":
                    require(
                        now[at]["name"] == sound["name"], "Live loaded another device"
                    )
                # Loading a sound can rename the track after it.
                edits.set_value(b, f"id {track}", clone["spec"]["name"], "name")
        step["after"] = dict(name=now[at]["name"], device=at)
    finally:
        # Also after a failure. Only this batch touched the clone, and its
        # removal compares the track with this description.
        with anyio.CancelScope(shield=True):
            clone["after"] = track_ops.branch(b, spec["track"])


def recipe(source, option, alias, name):
    """Operations that put one option on a clone of the source track."""
    row = option if isinstance(option, dict) else option.model_dump(exclude_none=True)
    controls = row.get("controls") or []
    ops = [
        dict(
            op="clone",
            track=source,
            alias=alias,
            name=name,
            clips="all",
            session_clips="empty",
            automation="preserve",
        ),
        dict(
            op="swap",
            track=alias,
            sound={k: v for k, v in row.items() if k != "controls"},
        ),
    ]
    return ops, controls


def parsed(rows):
    from pydantic import TypeAdapter

    import composition

    return TypeAdapter(list[composition.Step]).validate_python(rows)


def level(b, track):
    path = f"id {track} mixer_device volume"
    p = b.get(path, "name min max value is_enabled automation_state $display")
    got = units.parse(p.get("$display") or "")
    return path, p, got[0] if got and math.isfinite(got[0]) else None


def heard(path):
    """The numbers worth comparing between two sounds playing the same notes."""
    full = measure.describe(path)
    bands = full.get("band_energy_percent") or {}
    loud = full.get("integrated_lufs")
    loud = loud if isinstance(loud, (int, float)) and math.isfinite(loud) else None
    out = dict(lufs=loud, bands=bands)
    width = (full.get("stereo") or {}).get("low_end_side_to_mid_db")
    if width is not None:
        out["low_end_side_to_mid_db"] = width
    if loud is None or loud < QUIET:
        out["note"] = "Silent on these notes. Check its range and envelope"
    elif bands and sum(v for k, v in bands.items() if k not in ("sub", "bass")) < 1:
        out["note"] = "Almost nothing above the bass range. Small speakers may lose it"
    return out


def parts(b, track, span):
    """The MIDI in the section, so a silent comparison stops before any playback."""
    clips = b.get(f"id {track} arrangement_clips", CLIP)
    return [
        c
        for c in clips
        if c["is_midi_clip"] is True
        and c["muted"] is False
        and c["end_time"] > span.start
        and c["start_time"] < span.end
    ]


async def compare(b, track, bar, bars, options, preview):
    import composition
    import track_ops

    for o in options:
        check(o)
    song = b.song()
    check_copy(song, b.expected)
    rows = b.get("live_set tracks", "name mute is_foldable has_midi_input")
    index = edits.named(rows, track, "track") if isinstance(track, str) else track
    row = edits.at(rows, index)
    require(
        row["has_midi_input"] and row["is_foldable"] is not True,
        "Choose a MIDI track that plays the part",
    )
    instrument(chain(b, row["$id"]))
    require(
        parts(b, row["$id"], composition.section(song, bar, bars)),
        f"{row['name']} plays no MIDI in these bars. Write the notes on it first",
    )
    held = [t for rows_ in track_ops.solo_state(b) for t in rows_ if t["solo"]]
    require(not held, "Clear solos first")

    ticket = uuid.uuid4().hex
    clones, tail = [], []
    for letter, option in zip(LETTERS, options):
        alias = f"try_{letter}"
        ops, controls = recipe(index, option, alias, f"try {letter}")
        clones.append(ops[0])
        tail.append(ops[1])
        if controls:
            at = instrument(chain(b, row["$id"]))
            tail.append(
                dict(op="controls", track=alias, device=at, parameters=controls)
            )
        tail.append(dict(op="set", track=alias, field="mute", value=True))
    made = await composition.run(
        b,
        parsed(clones + tail),
        "Compare sounds",
        "sounds-" + ticket,
        None,
        "compose",
        1,
        2,
        False,
        [],
        apply=True,
    )
    require(made["verified"], f"{made.get('error')}. {made.get('recovery')}")
    now = b.get("live_set tracks", "name")
    voices = [("A", row["$id"], row["name"])] + [
        (letter, now[made["aliases"][f"try_{letter}"]]["$id"], option.name)
        for letter, option in zip(LETTERS, options)
    ]
    touched, takes, out, audio = {}, [], [], []

    def put(path, prop, value):
        if (path, prop) not in touched:
            touched[path, prop] = b.get(path, prop)[prop]
        edits.set_value(b, path, value, prop)

    def only(track):
        for _, other, _ in voices:
            put(
                f"id {other} mixer_device track_activator",
                "value",
                float(other == track),
            )

    async def record(pre):
        take = await b.capture(bar, bars, pre, 0)
        takes.append(take)
        return Path(take["directory"]) / "range.wav"

    try:
        for letter, ident, name in voices:
            only(ident)
            put(f"id {ident}", "solo", True)
            got = await anyio.to_thread.run_sync(heard, await record(0.5))
            edits.set_value(b, f"id {ident}", False, "solo")
            item = dict(option=letter, sound=name, **got)
            path, fader, db = level(b, ident)
            goal = out[0]["lufs"] if out else None
            if (
                letter != "A"
                and None not in (goal, got["lufs"], db)
                and min(goal, got["lufs"]) > QUIET
            ):
                top = units.parse(units.shown(b, path, [fader["max"]])[0])[0]
                wanted = min(top, db + goal - got["lufs"])
                left = goal - got["lufs"] - (wanted - db)
                if fader["automation_state"] or not fader["is_enabled"]:
                    item["unmatched_db"] = round(goal - got["lufs"], 1)
                else:
                    put(
                        path,
                        "value",
                        units.resolve(b, path, fader, f"{wanted:.1f} dB"),
                    )
                    item["fader_db"] = round(wanted, 1)
                    if left > 0.5:
                        item["unmatched_db"] = round(left, 1)
            audio.append(preview(await record(1), 0))
            out.append(item)
    finally:
        with anyio.CancelScope(shield=True):
            for (path, prop), value in reversed(touched.items()):
                edits.set_value(b, path, value, prop)
            tx = json.loads(
                (b.folder / (made["ticket"] + ".json")).read_text(encoding="utf8")
            )
            back = edits.restore(b, tx)
            save(b.folder / (made["ticket"] + "-rollback.json"), back)
            b.mix_cache = b.candidate = None
            retention.discard(b, takes)
    record_ = dict(
        track=row["$id"],
        name=row["name"],
        set=str(b.expected),
        song=song["$id"],
        options={
            letter: dict(
                sound=option.model_dump(exclude_none=True),
                fader_db=item.get("fader_db"),
            )
            for letter, option, item in zip(LETTERS, options, out[1:])
        },
    )
    save(b.folder / f"{ticket}-sounds.json", record_)
    return dict(
        ticket=ticket,
        track=row["name"],
        bar=bar,
        bars=bars,
        order="Audio blocks follow in this order, in the full mix at matched loudness",
        options=out,
        set_restored=True,
        next_step="Keep one with compare_sounds(ticket=..., keep=letter). A changes nothing.",
    ), audio


def chosen(b, ticket, keep):
    """The operations that keep one compared sound and retire the old track."""
    path = b.folder / f"{uuid.UUID(ticket).hex}-sounds.json"
    require(path.is_file(), "No sound comparison has this ticket")
    held = json.loads(path.read_text(encoding="utf8"))
    song = b.song()
    require(
        held["set"] == str(b.expected) and held["song"] == song["$id"],
        "The Set was reopened. Compare the sounds again",
    )
    require(keep in held["options"], f"Choose A or {', '.join(held['options'])}")
    ids = [t["$id"] for t in b.get("live_set tracks", "name")]
    require(held["track"] in ids, "The compared track is gone")
    index = ids.index(held["track"])
    option = held["options"][keep]
    ops, controls = recipe(index, option["sound"], "kept", held["name"][:64])
    if controls:
        at = instrument(chain(b, held["track"]))
        ops.append(dict(op="controls", track="kept", device=at, parameters=controls))
    if option["fader_db"] is not None:
        ops.append(
            dict(
                op="set",
                track="kept",
                field="volume",
                value=f"{option['fader_db']:.1f} dB",
            )
        )
    ops.append(dict(op="retire", track=index))
    return parsed(ops), f"Play {held['name']} with {option['sound']['name']}"


async def choose(b, ticket, keep):
    import composition

    if keep == "A":
        return dict(kept="A", changed=False)
    operations, intent = chosen(b, ticket, keep)
    # Repeating a call must not add a second track. Only a choice that was
    # rolled back, or that failed and left nothing behind, starts over.
    request = f"keep-{ticket}-{keep}"
    ids = (request if n == 1 else f"{request}-{n}" for n in itertools.count(1))
    request = next(r for r in ids if not composition.undone(b, r))
    result = await composition.run(
        b,
        operations,
        intent,
        request,
        None,
        "compose",
        1,
        2,
        False,
        [],
        apply=True,
    )
    if not result["verified"]:
        raise CheckFailed(f"{result['error']}. {result['recovery']}")
    return dict(
        kept=keep,
        **{k: result[k] for k in ("ticket", "verified", "aliases", "changes")},
        note="Automation of the old instrument's controls stayed on the old track.",
    )
