"""Native track duplication and scoped solo listening on a verified Set."""

from MCP_Server import extended_tools as upstream

import edits
import samplers
from bridge import check_copy
from listening import digest, require, save


def eligible(b, index):
    path = f"live_set tracks {index}"
    track, slots = b.read_many(
        [
            (
                path,
                "name is_foldable is_grouped group_track is_frozen arm implicit_arm solo has_midi_input has_audio_output",
            ),
            (path + " clip_slots", "has_clip"),
        ]
    )
    require(
        track["is_foldable"] is False and track["is_frozen"] is False,
        "Clone a single unfrozen audio or MIDI track, not a group",
    )
    require(
        track["arm"] is False
        and not track.get("implicit_arm")
        and track["solo"] is False,
        "Disarm and unsolo the source first",
    )
    require(
        all(slot["has_clip"] is False for slot in slots),
        "Cloning tracks containing Session clips is unsupported. Use an Arrangement-only source.",
    )
    return track


def musical_data(value):
    # Live gives duplicates their own object and note IDs.
    if isinstance(value, dict):
        return {
            k: musical_data(v) for k, v in value.items() if k not in ("$id", "note_id")
        }
    if isinstance(value, list):
        return [musical_data(v) for v in value]
    return value


_ENVELOPE_FIELDS = {
    f"{prefix} {suffix}"
    for prefix in ("Pe", "Fe")
    for suffix in (
        "Init",
        "A Slope",
        "Peak",
        "D Slope",
        "End",
        "R Slope",
        "Mode",
        "Loop",
        "Retrig",
        "R < Vel",
    )
}


def optional_envelopes(devices):
    # Live 12.4 can expose 83 controls on a saved Simpler and 63 on
    # its fresh duplicate. Match exactly the two optional envelope banks.
    banks = []
    for device in devices:
        for simpler, _, _ in samplers.leaves(device):
            params = simpler["parameters"]
            extra = [p for p in params if p["name"] in _ENVELOPE_FIELDS]
            if (
                len(extra) == len(_ENVELOPE_FIELDS)
                and {p["name"] for p in extra} == _ENVELOPE_FIELDS
                and all(p["automation_state"] == 0 for p in extra)
            ):
                simpler["parameters"] = [
                    p for p in params if p["name"] not in _ENVELOPE_FIELDS
                ]
                banks.append(digest(musical_data(extra)))
            else:
                banks.append(None)
    return banks


def matching_sound(a, b):
    return (
        a["sound"] == b["sound"]
        and len(a["banks"]) == len(b["banks"])
        and all(
            x == y or x is None or y is None for x, y in zip(a["banks"], b["banks"])
        )
    )


def describe(b, index):
    row = eligible(b, index)
    info = b.inspect(index)
    require(row["$id"] == info["$id"], "Track list changed")
    path = edits.ref(row)
    jobs = [
        (d, "parameters", edits.ref(d) + " parameters", "name value automation_state")
        for d in info["devices"]
    ]
    jobs.extend(
        (info, key, path + " mixer_device " + key, "value automation_state")
        for key in ("volume", "panning")
    )
    for clip in info["clips"]:
        require(clip["is_recording"] is False, "Recording clip")
        jobs.append(
            (
                clip,
                "content",
                edits.ref(clip),
                None
                if clip["is_midi_clip"]
                else "file_path gain pitch_coarse pitch_fine warping warp_mode",
            )
        )
    b.populate(jobs)
    samplers.fingerprint_samples(b, [info])
    banks = optional_envelopes(info["devices"])
    b.populate(
        [
            (c, "markers", edits.ref(c) + " warp_markers", "beat_time sample_time")
            for c in info["clips"]
            if not c["is_midi_clip"] and c["content"].get("warping") is True
        ]
    )
    clips = info.pop("clips")
    info.pop("name")
    return dict(
        id=row["$id"],
        banks=banks,
        group=(row.get("group_track") or {}).get("$id"),
        sound=digest(musical_data(info)),
        content=digest(musical_data(clips)),
        clips=[c["$id"] for c in clips],
        name=row["name"],
        devices=[d["name"] for d in info["devices"]],
    )


def ids(b):
    return [t["$id"] for t in b.get("live_set tracks", "name")]


def snapshot(b, spec):
    original = describe(b, spec["track"])
    require(original["id"] == spec["source_id"], "Source moved")
    return dict(source=original, tracks=ids(b))


def owned(b, step):
    index = step["spec"]["track"] + 1
    expected = step["before"]["tracks"]
    current = ids(b)
    require(
        len(current) == len(expected) + 1
        and current[:index] + current[index + 1 :] == expected
        and current[index] not in expected
        and current[index] == step.get("owned", current[index]),
        "Unexpected track insertion or changed track order",
    )
    return index, current[index]


def duplicate(b, step):
    spec = step["spec"]
    original = step["before"]["source"]
    with upstream.playhead_put_back(), upstream.arms_put_back():
        edits.call(b, "live_set", "duplicate_track", spec["track"])
        index, step["owned"] = owned(b, step)
        new = describe(b, index)
        require(
            new["id"] == step["owned"]
            and matching_sound(new, original)
            and all(new[k] == original[k] for k in ("content", "group"))
            and set(new["clips"]).isdisjoint(original["clips"]),
            "Native clone differs from source. Inspect the new track.",
        )
        target = "id " + str(step["owned"])
        if spec["clips"] == "empty":
            for clip_id in reversed(new["clips"]):
                edits.call(b, target, "delete_clip", upstream.ref("id " + str(clip_id)))
        edits.set_value(b, target, spec["name"], "name")
    after = describe(b, index)
    require(
        after["name"] == spec["name"]
        and matching_sound(after, original)
        and after["id"] == step["owned"]
        and after["group"] == original["group"]
        and (
            not after["clips"]
            if spec["clips"] == "empty"
            else after["content"] == original["content"]
        ),
        "Clone readback mismatch",
    )
    require(describe(b, spec["track"]) == original, "Source changed during duplication")
    if step["view"].get("detail_clip"):
        current = b.state()
        if (
            current["view"].get("detail_clip")
            and current["view"]["detail_clip"]["$id"] in new["clips"]
        ):
            current["view"] = step["view"]
            b.verify_restore(current)
    return after


def remove(b, step):
    index, _ = owned(b, step)
    require(
        describe(b, index) == step["after"], "Clone changed. Inspect before rollback."
    )
    with upstream.playhead_put_back(), upstream.arms_put_back():
        edits.call(b, "live_set", "delete_track", index)
    require(ids(b) == step["before"]["tracks"], "Check restored track order")


def solo_state(b):
    tracks, returns = b.read_many(
        [("live_set tracks", "name solo"), ("live_set return_tracks", "name solo")]
    )
    return tracks, returns


async def solo_capture(b, indices, bar, bars, pre, tail):
    import uuid

    song = b.song()
    check_copy(song, b.expected)
    tracks, returns = solo_state(b)
    require(
        1 <= len(indices) <= 16 and len(set(indices)) == len(indices),
        "Choose 1–16 distinct track indices",
    )
    requested = [edits.at(tracks, i) for i in indices]
    require(
        all(t["solo"] is False for t in tracks + returns),
        "Existing solo detected. Clear it first or use a normal listen.",
    )
    view = b.state()["view"]
    before = b.fingerprint(expected_view=view)
    token = b.folder / (uuid.uuid4().hex + "-solo.json")
    save(token, dict(song=song["$id"], tracks=tracks, returns=returns, indices=indices))
    b.mix_cache = b.candidate = None
    active = []

    def verify():
        current = b.song()
        check_copy(current, b.expected)
        require(
            current["$id"] == song["$id"]
            and solo_state(b)
            == ([dict(t, solo=t["$id"] in active) for t in tracks], returns),
            f"Solo or track list changed. Check {token.name} before editing.",
        )

    try:
        for t in requested:
            verify()
            active.append(t["$id"])
            edits.set_value(b, edits.ref(t), True, "solo")
        verify()
        take = await b.capture(bar, bars, pre, tail)
    finally:
        for ident in reversed(active):
            current = b.song()
            check_copy(current, b.expected)
            require(current["$id"] == song["$id"], "Set changed during solo")
            if any(
                t["$id"] == ident and t["solo"] is True
                for t in b.get("live_set tracks", "solo")
            ):
                edits.set_value(b, "id " + str(ident), False, "solo")
        active.clear()
        verify()
    require(
        b.fingerprint(expected_view=view) == before, "Check the Set after solo capture"
    )
    return take
