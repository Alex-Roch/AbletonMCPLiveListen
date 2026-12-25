"""Free a section of an existing track, and place one sound in it as audio hits.

Live has no call that takes a clip away and brings the same object back. Clearing
therefore moves clips to a muted "(old)" track, where they stay audible to a human
who wants them, and rollback copies them home again.
"""

from collections import Counter
from pathlib import Path

from MCP_Server import extended_tools as upstream

import arrange
import audio_clips
import edits
from bridge import CLIP
from handover import GREY, OLD
from listening import require

EPS = arrange.EPS
LOOSE = 1e-4  # beats. Unwarped audio stores its length in seconds
MOST = 256


def spot(b, tracks, index, found, claimed, intervals):
    """An "(old)" track that already holds this track's material and has room.

    intervals has what each track holds by then, where this batch changes it.
    """
    name = store_name(tracks[index]["name"])
    for i, row in enumerate(tracks):
        if (
            i == index
            or row["name"] != name
            or row["is_foldable"] is True
            or row.get("is_frozen") is True
            or row["has_midi_input"] != tracks[index]["has_midi_input"]
            or i in claimed
            or b.get(edits.ref(row), "mute")["mute"] is not True
        ):
            continue
        held = intervals.get(i)
        if held is None:
            held = arrange.spans(b.get(edits.ref(row) + " arrangement_clips", CLIP))
        if arrange.free(held, arrange.spans(found)):
            intervals[i] = held
            return i
    return None


def store_name(name):
    return name if name.startswith(OLD) else (OLD + name)[:64]


def copies(b, track, jobs):
    """Duplicate clips onto a track, in order. A later copy shortens an earlier one."""
    for i in range(0, len(jobs), arrange.BATCH):
        chunk = jobs[i : i + arrange.BATCH]
        rows = b.send_command(
            "batch",
            dict(
                commands=[
                    upstream.op_call(
                        f"id {track}",
                        "duplicate_clip_to_arrangement",
                        upstream.ref(f"id {ident}"),
                        float(at),
                    )
                    for ident, at in chunk
                ],
                stop_on_error=True,
            ),
        )["results"]
        require(
            len(rows) == len(chunk) and all(r["status"] == "success" for r in rows),
            "Live refused a clip copy",
        )


def matching(old, new, tempo, returned=()):
    """Same clips in the same places. returned maps the IDs of clips brought back."""
    returned = dict(returned)
    return len(old) == len(new) and all(
        returned.get(y["$id"], y["$id"]) == x["$id"]
        and abs(x["start_time"] - y["start_time"]) < LOOSE
        and abs(x["end_time"] - y["end_time"]) < LOOSE
        and not arrange.differences(x, y, tempo)
        for x, y in zip(in_order(old), in_order(new))
    )


def in_order(clips):
    return sorted(clips, key=lambda c: c["start_time"])


def snapshot_clear(b, spec):
    before = arrange.snapshot(b, spec)
    before["tracks"] = [t["$id"] for t in b.get("live_set tracks", "name")]
    if not spec["new"]:
        row = edits.at(b.get("live_set tracks", "name"), spec["store"])
        require(row["name"] == spec["name"], "The (old) track changed")
        before["store"] = dict(track=row, clips=arrange.read(b, row["$id"]))
    return before


def new_track(b, step):
    before, spec = step["before"], step["spec"]
    midi = before["clips"][0]["is_midi_clip"] is True
    edits.call(b, "live_set", "create_midi_track" if midi else "create_audio_track", -1)
    rows = b.get("live_set tracks", "name")
    require(
        [t["$id"] for t in rows[:-1]] == before["tracks"]
        and spec["store"] == len(rows) - 1,
        "Track list changed",
    )
    row = rows[-1]
    step["owned"] = row["$id"]
    step["owned_ids"] = [row["$id"]]
    edits.set_value(b, edits.ref(row), spec["name"], "name")
    edits.set_value(b, edits.ref(row), GREY, "color_index")
    edits.set_value(b, edits.ref(row), True, "mute")
    return row["$id"]


def clear(b, step):
    before, spec = step["before"], step["spec"]
    track = before["track"]["$id"]
    moving = [s["id"] for s in spec["sources"]]
    old = [c for c in before["clips"] if c["$id"] in moving]
    tempo = b.song()["tempo"]
    held = before.get("store", {}).get("clips", [])
    require(
        arrange.free(arrange.spans(held), arrange.spans(old)),
        "Another clip is in the way on the (old) track",
    )
    with upstream.playhead_put_back(), upstream.arms_put_back():
        try:
            store = (
                new_track(b, step) if spec["new"] else before["store"]["track"]["$id"]
            )
            step["store"] = store
            copies(b, store, [(c["$id"], c["start_time"]) for c in old])
            now = arrange.read(b, store)
            ids = {c["$id"] for c in held}
            new = [c for c in now if c["$id"] not in ids]
            require(
                [c for c in now if c["$id"] in ids] == held
                and matching(
                    old,
                    new,
                    tempo,
                    zip(
                        [c["$id"] for c in in_order(new)],
                        [c["$id"] for c in in_order(old)],
                    ),
                ),
                "The clips did not move over unchanged",
            )
            step["owned_clips"] = [c["$id"] for c in new]
            step["moved"] = [
                [x["$id"], y["$id"]] for x, y in zip(in_order(old), in_order(new))
            ]
        except BaseException:
            # Nothing has left the track yet. Take only the copies away.
            drop_store(b, step, held)
            raise
        # Every clip is safe on the other track before the first one goes.
        arrange.delete(b, track, moving)
    left = arrange.read(b, track)
    require(
        left == [c for c in before["clips"] if c["$id"] not in moving],
        "Other clips on the track changed",
    )
    return dict(track=left, store=now)


def drop_store(b, step, held):
    if step["spec"]["new"]:
        rows = [t["$id"] for t in b.get("live_set tracks", "name")]
        if step.get("owned") in rows:
            edits.call(b, "live_set", "delete_track", rows.index(step["owned"]))
    elif "store" in step:
        ids = {c["$id"] for c in held}
        arrange.delete(
            b,
            step["store"],
            [c["$id"] for c in arrange.read(b, step["store"]) if c["$id"] not in ids],
        )


def put_back(b, step, returned):
    """Copy the clips home. Adds {new ID: old ID} to returned, as Live renumbers them."""
    before, spec = step["before"], step["spec"]
    track, store = before["track"]["$id"], step["store"]
    tempo = b.song()["tempo"]
    held = before.get("store", {}).get("clips", [])
    now = arrange.read(b, store)
    here = arrange.read(b, track)
    require(
        now == step["after"]["store"]
        and matching(step["after"]["track"], here, tempo, returned),
        "The moved clips or their neighbours changed. Inspect before rollback.",
    )
    if spec["new"]:
        rows = b.get("live_set tracks", "name")
        path = f"id {store}"
        require(
            rows[-1]["$id"] == store
            and [t["$id"] for t in rows[:-1]] == before["tracks"]
            and not b.get(path + " devices", "name")
            and not any(s["has_clip"] for s in b.get(path + " clip_slots", "has_clip")),
            "New material on the (old) track. Inspect before rollback.",
        )
    places = {c["$id"]: c["start_time"] for c in now}
    known = {c["$id"] for c in here}
    with upstream.playhead_put_back(), upstream.arms_put_back():
        copies(b, track, [(there, places[there]) for _, there in step["moved"]])
        full = arrange.read(b, track)
        new = in_order([c for c in full if c["$id"] not in known])
        require(len(new) == len(step["moved"]), "Live did not return every clip")
        returned.update(
            {c["$id"]: old for c, (old, _) in zip(new, step["moved"], strict=True)}
        )
        require(
            matching(before["clips"], full, tempo, returned),
            "The clips did not return unchanged. They are still on the (old) track.",
        )
        if spec["new"]:
            edits.call(b, "live_set", "delete_track", len(before["tracks"]))
        else:
            arrange.delete(b, store, step["owned_clips"])
            require(arrange.read(b, store) == held, "Check the (old) track")


def usual(b, clips):
    """The first clip of the file a track plays most, so its own sound is the default."""
    paths = b.read_many([(edits.ref(c), "file_path") for c in clips])
    count = Counter(p["file_path"] for p in paths)
    require(count, "This track has no sound yet. Give path")
    first = {}
    for c, p in zip(clips, paths):
        first.setdefault(p["file_path"], c)
    return first[max(count, key=lambda p: count[p])]


def starts(text, step, span):
    cells = [c for c in text if c not in " |"]
    require(
        cells and set(cells) <= set("x.-") and "x" in cells,
        "Write hits as x and . for a rest. Every hit plays at the sound's own level",
    )
    count = int((span.end - span.start) / step + 1e-6)
    out = [
        round(span.start + i * step, 6)
        for i in range(count)
        if cells[i % len(cells)] == "x"
    ]
    require(1 <= len(out) <= MOST, f"Place 1 to {MOST} hits per operation")
    return out


def lengths(at, natural, end):
    """Each hit rings until it ends, the next one starts or the section is over."""
    return [
        min(natural, following - start)
        for start, following in zip(at, [*at[1:], end], strict=True)
    ]


def shape(clip, length, tempo):
    """Properties that make a one-shot of this many beats out of what a clip plays."""
    content = clip["content"]
    left = clip["start_marker"] if clip["looping"] else clip["loop_start"]
    beats = clip["end_time"] - clip["start_time"]
    if clip["looping"]:
        require(
            left >= clip["loop_start"] - EPS and left + beats <= clip["loop_end"] + EPS,
            "That clip is a loop. Choose a one-shot",
        )
    wanted = beats if length is None else min(beats, length)
    rate = 1
    if content["warping"] is False:
        rate = (
            60
            / tempo
            * 2 ** ((content["pitch_coarse"] + content["pitch_fine"] / 100) / 12)
        )
    if not clip["looping"] and wanted >= beats - LOOSE:
        return {}, rate
    end = left + wanted * rate
    return dict(looping=False, loop_start=left, start_marker=left, loop_end=end), rate


def astray(model, clip, start, beats):
    """What a placed hit does not share with the prepared clip."""
    want = dict(
        arrange.shape(model)["content"],
        starts=start,
        ends=start + beats,
        offset=model["loop_start"],
        muted=False,
    )
    have = dict(
        arrange.shape(clip)["content"],
        starts=clip["start_time"],
        ends=clip["end_time"],
        offset=clip["loop_start"],
        muted=clip["muted"],
    )
    return [
        f"{k} {have.get(k)} instead of {v}"
        for k, v in want.items()
        if not (
            abs(have[k] - v) < LOOSE
            if type(v) in (int, float) and type(have.get(k)) in (int, float)
            else have.get(k) == v
        )
    ]


def hit(b, step):
    before, spec = step["before"], step["spec"]
    track, tempo = before["track"]["$id"], b.song()["tempo"]
    known = {c["$id"] for c in before["clips"]}
    at = spec["starts"]
    # The pattern is copied from one prepared clip far behind everything else.
    far = max([spec["end"], *(c["end_time"] for c in before["clips"])]) + 64
    with upstream.playhead_put_back(), upstream.arms_put_back():
        try:
            if "path" in spec:
                file = audio_clips.imported(b.expected.parent, spec["file"])
                path = edits.ref(
                    edits.call(b, f"id {track}", "create_audio_clip", file, far)[
                        "result"
                    ]
                )
                audio_clips.write(b, path, dict(looping=False))
                audio_clips.write(b, path, dict(warping=False))
                # Live's warp analysis can move the start to the first transient.
                audio_clips.write(
                    b,
                    path,
                    dict(
                        name=Path(spec["path"]).stem[:60],
                        gain=0.4,
                        **audio_clips.bounds(0.0, spec["file"]["seconds"]),
                    ),
                )
            else:
                copies(b, track, [(spec["model"], far)])
            (model,) = [c for c in arrange.read(b, track) if c["$id"] not in known]
            path = edits.ref(model)
            props, rate = shape(model, spec.get("length"), tempo)
            if "gain" in spec:
                props["gain"] = spec["gain"]
            if props:
                audio_clips.write(b, path, props)
            (model,) = [c for c in arrange.read(b, track) if c["$id"] not in known]
            natural = model["end_time"] - model["start_time"]
            wanted = lengths(at, natural, spec["end"])
            require(
                arrange.free(
                    arrange.spans(before["clips"]),
                    [(t, t + n) for t, n in zip(at, wanted)],
                ),
                "Another clip is in the way. Clear the section first",
            )
            fits = [t for t in at if t + natural <= spec["end"] + LOOSE]
            copies(b, track, [(model["$id"], t) for t in fits])
            for start, beats in list(zip(at, wanted))[len(fits) :]:
                # These would ring past the section, so each is cut beforehand.
                audio_clips.write(
                    b, path, dict(loop_end=model["loop_start"] + beats * rate)
                )
                copies(b, track, [(model["$id"], start)])
            arrange.delete(b, track, [model["$id"]])
            now = arrange.read(b, track)
            new = in_order([c for c in now if c["$id"] not in known])
            require(
                [c for c in now if c["$id"] in known] == before["clips"],
                "Other clips on the track changed",
            )
            require(
                len(new) == len(at), f"Live kept {len(new)} of {len(at)} placed hits"
            )
            for c, start, beats in zip(new, at, wanted):
                odd = astray(model, c, start, beats)
                require(
                    not odd, f"The hit at beat {start:g} differs: {'; '.join(odd[:3])}"
                )
        except BaseException:
            arrange.delete(
                b,
                track,
                [
                    c["$id"]
                    for c in b.get(f"id {track} arrangement_clips", CLIP)
                    if c["$id"] not in known
                ],
            )
            raise
    step["owned_clips"] = [c["$id"] for c in now if c["$id"] not in known]
    return [c for c in now if c["$id"] not in known]
