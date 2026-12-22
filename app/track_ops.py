"""Native track duplication and scoped solo listening on a verified Set."""

from MCP_Server import extended_tools as upstream

import edits
import samplers
from bridge import CONTROL, check_copy, steady, still
from listening import digest, require, save


def layout(b, index, *, validate=True):
    """Live lists a group immediately followed by its descendants, even folded."""
    rows = b.get(
        "live_set tracks",
        "name is_foldable is_grouped group_track is_frozen arm implicit_arm can_be_armed solo has_midi_input has_audio_output",
    )
    root = edits.at(rows, index)
    members = [root]
    parents = {root["$id"]}
    if root["is_foldable"] is True:
        for row in rows[index + 1 :]:
            parent = (row.get("group_track") or {}).get("$id")
            if parent not in parents:
                break
            members.append(row)
            if row["is_foldable"]:
                parents.add(row["$id"])
        require(
            len(members) > 1
            and not any(
                (t.get("group_track") or {}).get("$id") in parents
                for t in rows[index + len(members) :]
            ),
            "Unresolved group membership",
        )
    if not validate:
        return members
    for row in members:
        require(
            type(row["is_foldable"]) is bool and type(row["is_frozen"]) is bool,
            "Unknown group or freeze state",
        )
        require(
            (
                row["is_foldable"]
                or (row["arm"] is False and row.get("implicit_arm") is False)
            )
            and row["solo"] is False,
            "Disarm and unsolo the source and all its children first",
        )
        require(
            not row.get("is_grouped") or (row.get("group_track") or {}).get("$id"),
            "Unknown group parent",
        )
    return members


def inside(b, tracks, group):
    """A group's ID and its last direct member.

    A track Live creates just before that member joins the group. One created
    after it would land outside.
    """
    if isinstance(group, str):
        group = edits.named(tracks, group, "group")
    require(edits.at(tracks, group)["is_foldable"] is True, "Choose a group track")
    members = layout(b, group, validate=False)
    root = members[0]["$id"]
    last = max(
        i
        for i, row in enumerate(members)
        if (row.get("group_track") or {}).get("$id") == root
    )
    return root, group + last


def inspect_track(b, index):
    """Show the clone boundary without requiring a writable or idle Set."""
    info = b.inspect(index)
    members = layout(b, index, validate=False)
    require(members[0]["$id"] == info["$id"], "Track list changed")
    info["is_frozen"] = members[0]["is_frozen"]
    info["group_track"] = members[0]["group_track"]
    mixer = edits.ref(info) + " mixer_device "
    volume, pan = b.read_many(
        [(mixer + "volume", "value $display"), (mixer + "panning", "value $display")]
    )
    info["volume"] = volume.get("$display", volume["value"])
    info["pan"] = pan.get("$display", pan["value"])
    if len(members) > 1:
        indices = {t["$id"]: index + i for i, t in enumerate(members)}
        info["members"] = [
            dict(
                index=indices[t["$id"]],
                name=t["name"],
                parent=indices.get((t.get("group_track") or {}).get("$id")),
                frozen=t["is_frozen"],
            )
            for t in members[1:]
        ]
    path = edits.ref(info) + " clip_slots"
    (slots,) = b.read_many([(path, "has_clip")], [" clip_slots"])
    occupied = [i for i, t in enumerate(slots) if t["has_clip"] is True]
    info["session_clips"] = [
        dict(slot=i, **clip)
        for i, clip in zip(
            occupied,
            b.read_many(
                [
                    (
                        f"{path} {i} clip",
                        "name is_midi_clip is_recording is_playing is_triggered",
                    )
                    for i in occupied
                ]
            ),
            strict=True,
        )
    ]
    # Each distinct file once, so a clip leads straight to a sample worth reusing.
    audio = [c for c in info["clips"] if c["is_midi_clip"] is False]
    files = {}
    for clip, source in zip(
        audio, b.read_many([(edits.ref(c), "file_path") for c in audio]), strict=True
    ):
        path = source.get("file_path")
        if isinstance(path, str):
            clip["file"] = files.setdefault(path, len(files))
    if files:
        info["files"] = list(files)
    return info


def slot_data(b, row):
    path = edits.ref(row) + " clip_slots"
    (slots,) = b.read_many([(path, "has_clip has_stop_button")], [" clip_slots"])
    require(
        all(type(slot.get("has_clip")) is bool for slot in slots),
        "Unknown Session slot state",
    )
    occupied = [i for i, s in enumerate(slots) if s["has_clip"]]
    clips = b.read_many(
        [
            (
                f"{path} {i} clip",
                "name color_index muted start_marker end_marker loop_start loop_end looping is_midi_clip is_recording is_playing is_triggered launch_mode launch_quantization",
            )
            for i in occupied
        ]
    )
    for i, clip in zip(occupied, clips, strict=True):
        require(
            all(
                clip.get(k) is False
                for k in ("is_recording", "is_playing", "is_triggered")
            )
            and type(clip.get("is_midi_clip")) is bool
            and "$id" in clip,
            "Stop Session playback, recording and queued clips before cloning",
        )
        clip["slot"] = i
    content(b, clips)
    return dict(
        stops=digest([x.get("has_stop_button") for x in slots]),
        data=digest(musical_data(clips)),
        clips=[dict(slot=c["slot"], id=c["$id"]) for c in clips],
    )


def content(b, clips):
    b.populate(
        [
            (
                c,
                "content",
                edits.ref(c),
                None
                if c["is_midi_clip"]
                else "file_path gain pitch_coarse pitch_fine warping warp_mode",
            )
            for c in clips
        ]
    )
    b.populate(
        [
            (c, "markers", edits.ref(c) + " warp_markers", "beat_time sample_time")
            for c in clips
            if not c["is_midi_clip"] and c["content"].get("warping") is True
        ]
    )


def preflight(b, index, clips, session):
    members = layout(b, index)
    slots = [slot_data(b, r) for r in members]
    frozen = any(t["is_frozen"] for t in members)
    require(
        not frozen or (clips == "all" and session == "all"),
        "Frozen tracks need a full clone. Unfreeze the copy in Live before clearing material.",
    )
    return members, slots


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


def describe(b, index, row):
    info = b.inspect(index)
    require(row["$id"] == info["$id"], "Track list changed")
    path = edits.ref(row)
    jobs = [
        (d, "parameters", edits.ref(d) + " parameters", "name " + CONTROL)
        for d in info["devices"]
    ]
    jobs.extend(
        (info, key, path + " mixer_device " + key, CONTROL)
        for key in ("volume", "panning")
    )
    b.populate(jobs)
    samplers.fingerprint_samples(b, [info])
    for control in (info["volume"], info["panning"], *info["sends"]):
        still(control)
    for device in info["devices"]:
        steady(device)
    banks = optional_envelopes(info["devices"])
    clips = info.pop("clips")
    require(all(c["is_recording"] is False for c in clips), "Recording clip")
    content(b, clips)
    info.pop("name")
    parent = row.get("group_track") or {}
    route = info.get("output_routing_type")
    # A new group has a different Live-generated track number and display name.
    if (
        parent.get("$id")
        and isinstance(route, dict)
        and route.get("display_name") == parent.get("name")
    ):
        info["output_routing_type"] = {"parent": True}
    return dict(
        id=row["$id"],
        banks=banks,
        group=parent.get("$id"),
        frozen=row["is_frozen"],
        folder=row["is_foldable"],
        sound=digest(musical_data(info)),
        content=digest(musical_data(clips)),
        clips=[c["$id"] for c in clips],
        session=slot_data(b, row),
        name=row["name"],
        devices=[d["name"] for d in info["devices"]],
    )


def branch(b, index):
    nodes = [describe(b, index + i, r) for i, r in enumerate(layout(b, index))]
    return dict(
        id=nodes[0]["id"],
        nodes=nodes,
        devices=nodes[0]["devices"],
        name=nodes[0]["name"],
        clips=[clip for n in nodes for clip in n["clips"]],
        banks=[bank for n in nodes for bank in n["banks"]],
    )


def verify_tree(original, new, arrangement=True, session=True):
    require(len(original["nodes"]) == len(new["nodes"]), "Incomplete group copy")
    mapping = {x["id"]: y["id"] for x, y in zip(original["nodes"], new["nodes"])}

    def clip_ids(tree):
        return set(tree["clips"]) | {
            clip["id"] for n in tree["nodes"] for clip in n["session"]["clips"]
        }

    require(
        clip_ids(original).isdisjoint(clip_ids(new)), "Duplicate refers to source clip"
    )
    for x, y in zip(original["nodes"], new["nodes"]):
        require(
            y["group"] == mapping.get(x["group"], x["group"])
            and y["folder"] == x["folder"]
            and y["frozen"] == x["frozen"]
            and matching_sound(x, y),
            f"Clone routing, freeze state or device mismatch on {x['name']}",
        )
        require(
            y["content"] == x["content"] if arrangement else not y["clips"],
            "Arrangement clone mismatch",
        )
        require(
            y["session"]["stops"] == x["session"]["stops"]
            and (
                y["session"]["data"] == x["session"]["data"]
                if session
                else not y["session"]["clips"]
            ),
            "Session clone mismatch",
        )


def guard_sessions(b, tx):
    # The legacy Arrangement fingerprint omits Session slots. Check every
    # copied member before reversing even the last dependent mixer edit.
    for step in tx["steps"]:
        if step["spec"]["kind"] != "clone":
            continue
        nodes = step["after"].get("nodes", [])
        current = b.read_many(
            [("id " + str(n["id"]), "group_track is_frozen is_foldable") for n in nodes]
        )
        for node, live in zip(nodes, current, strict=True):
            require(
                live["$id"] == node["id"]
                and live["is_frozen"] == node["frozen"]
                and live["is_foldable"] == node["folder"]
                and (live.get("group_track") or {}).get("$id") == node["group"],
                "Clone membership or freeze state changed",
            )
            row = {"$id": node["id"]}
            require(
                slot_data(b, row) == node["session"],
                "Cloned Session material changed. Inspect before rollback.",
            )


def simpler_index(b, spec):
    """Resolve a shared Simpler control after Live hides its optional banks."""
    info = edits.parameters(b, spec["track"], spec["device"])
    matches = [p for p in info["parameters"] if p["name"] == spec["name"]]
    require(
        info["device"]["class_name"] == samplers.SIMPLER
        and len(matches) == 1
        and all(matches[0][k] == v for k, v in spec["simpler_source"].items()),
        "Simpler control unavailable, ambiguous or changed on the clone. Inspect the copy first.",
    )
    return matches[0]["index"]


def ids(b):
    return [t["$id"] for t in b.get("live_set tracks", "name")]


def snapshot(b, spec):
    original = branch(b, spec["track"])
    require(
        [n["id"] for n in original["nodes"]] == spec["source_ids"]
        and digest(
            [(n["id"], n["frozen"], n["folder"], n["group"]) for n in original["nodes"]]
        )
        == spec["layout_revision"]
        and digest([n["session"] for n in original["nodes"]])
        == spec["session_revision"],
        "Source membership or Session material changed",
    )
    return dict(source=original, tracks=ids(b))


def owned(b, step):
    width = len(step["spec"]["source_ids"])
    index = step["spec"]["track"] + width
    expected = step["before"]["tracks"]
    current = ids(b)
    inserted = current[index : index + width]
    require(
        len(inserted) == width
        and current[:index] + current[index + width :] == expected
        and set(inserted).isdisjoint(expected)
        and inserted == step.get("owned_ids", inserted),
        "Unexpected track insertion or changed track order",
    )
    return index, inserted


def duplicate(b, step):
    spec = step["spec"]
    original = step["before"]["source"]
    with upstream.playhead_put_back(), upstream.arms_put_back():
        edits.call(b, "live_set", "duplicate_track", spec["track"])
        index, step["owned_ids"] = owned(b, step)
        step["owned"] = step["owned_ids"][0]
        new = branch(b, index)
        require(
            [n["id"] for n in new["nodes"]] == step["owned_ids"],
            "Unexpected clone membership",
        )
        verify_tree(original, new)
        for node in new["nodes"]:
            target = "id " + str(node["id"])
            if spec["clips"] == "empty":
                for clip_id in reversed(node["clips"]):
                    edits.call(
                        b, target, "delete_clip", upstream.ref("id " + str(clip_id))
                    )
            if spec["session_clips"] == "empty":
                for clip in node["session"]["clips"]:
                    slot = target + " clip_slots " + str(clip["slot"])
                    require(
                        b.get(slot + " clip", "name")["$id"] == clip["id"],
                        "Session clip changed",
                    )
                    edits.call(b, slot, "delete_clip")
        edits.set_value(b, "id " + str(step["owned"]), spec["name"], "name")
    after = branch(b, index)
    require(
        after["name"] == spec["name"]
        and [n["id"] for n in after["nodes"]] == step["owned_ids"],
        "Clone readback mismatch",
    )
    verify_tree(original, after, spec["clips"] == "all", spec["session_clips"] == "all")
    require(branch(b, spec["track"]) == original, "Source changed during duplication")
    if step["view"].get("detail_clip"):
        current = b.state()
        current["view"] = step["view"]
        b.verify_restore(current)
    return after


def remove(b, step):
    if "owned_ids" not in step:
        # Previous batches only supported single unfrozen tracks with empty slots.
        step = dict(
            step,
            owned_ids=[step["owned"]],
            spec=dict(step["spec"], source_ids=[step["spec"]["source_id"]]),
        )
        index, _ = owned(b, step)
        current = branch(b, index)
        row = current["nodes"][0]
        require(
            len(current["nodes"]) == 1
            and not row["session"]["clips"]
            and not row["frozen"]
            and all(row.get(k) == v for k, v in step["after"].items()),
            "Legacy clone changed",
        )
        step["after"] = current
    index, _ = owned(b, step)
    require(
        branch(b, index) == step["after"],
        "Clone or Session material changed. Inspect before rollback.",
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
