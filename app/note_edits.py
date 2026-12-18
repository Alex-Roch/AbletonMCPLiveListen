"""Patch existing notes by stable Live ID. Never replace the clip or note vector."""

from copy import deepcopy
from math import isfinite
from listening import require

FIELDS = {
    "pitch": (0, 127),
    "velocity": (1, 127),
    "velocity_deviation": (-127, 127),
    "release_velocity": (0, 127),
    "start_time": (0, 1e8),
    "duration": (1 / 960, 1e8),
    "probability": (0, 1),
}
EPS = 1e-6


def order(data):
    return sorted(data["notes"], key=lambda n: n["note_id"])


def equivalent(a, b):
    if (
        a["track"] != b["track"]
        or a["clip"] != b["clip"]
        or len(a["notes"]) != len(b["notes"])
    ):
        return False
    return all(
        x.keys() == y.keys()
        and all(
            abs(x[k] - y[k]) <= EPS
            if k in ("start_time", "duration", "probability")
            else x[k] == y[k]
            for k in x
        )
        for x, y in zip(order(a), order(b))
    )


def plan(before, changes, span):
    clip = before["clip"]
    length = clip["end_time"] - clip["start_time"]
    require(
        not clip["muted"]
        and clip["start_marker"] == 0
        and (
            not clip["looping"]
            or (clip["loop_start"] == 0 and clip["loop_end"] >= length)
        ),
        "Use a playing, untrimmed, single-pass MIDI clip",
    )
    require(1 <= len(changes) <= 128, "Supply 1 to 128 note patches")
    result = deepcopy(before)
    by_id = {n["note_id"]: n for n in result["notes"]}
    seen = set()
    for patch in changes:
        i = patch["note_id"]
        fields = patch.keys() - {"note_id"}
        require(
            i in by_id and i not in seen and fields and fields <= FIELDS.keys(),
            "Stale, duplicate or empty note patch",
        )
        seen.add(i)
        n = by_id[i]
        require(fields <= n.keys(), "Live did not report the requested field")
        require(any(abs(n[k] - patch[k]) > EPS for k in fields), "Unchanged note")
        for k in fields:
            lo, hi = FIELDS[k]
            v = patch[k]
            require(
                type(v) in (int, float)
                and isfinite(v)
                and lo <= v <= hi
                and (k not in ("pitch", "velocity") or type(v) is int),
                "Invalid note field",
            )
        for item in (n, {**n, **patch}):
            left = item["start_time"]
            right = left + item["duration"]
            require(
                0 <= left
                and right <= length + EPS
                and span.start <= left + clip["start_time"]
                and right + clip["start_time"] <= span.end + EPS,
                "Both note positions must fit inside the clip and audition",
            )
        n.update(patch)
    for i in seen:
        a = by_id[i]
        for j, b in by_id.items():
            if i != j and a["pitch"] == b["pitch"]:
                require(
                    a["start_time"] + a["duration"] <= b["start_time"] + EPS
                    or b["start_time"] + b["duration"] <= a["start_time"] + EPS,
                    "Overlapping notes of the same pitch",
                )
    return result


def ramp(before, ids, first, last):
    chosen = sorted(
        (n for n in before["notes"] if n["note_id"] in ids),
        key=lambda n: n["start_time"],
    )
    require(
        2 <= len(ids) <= 128
        and len(chosen) == len(ids) == len(set(ids))
        and all(type(v) is int and 1 <= v <= 127 for v in (first, last))
        and all(not n["mute"] for n in chosen),
        "Select 2–128 distinct sounding notes and velocities 1–127",
    )
    start = chosen[0]["start_time"]
    duration = chosen[-1]["start_time"] - start
    require(duration > 0, "Select at least two different onsets")
    changes = []
    for n in chosen:
        value = round(first + (last - first) * (n["start_time"] - start) / duration)
        if value != n["velocity"]:
            changes.append(dict(note_id=n["note_id"], velocity=value))
    require(changes, "Ramp already in place")
    return changes


def read(b, tx):
    spec = tx["spec"]
    return b.notes(spec["track"], spec["clip"])


def write(b, tx, inverse=False):
    source, target = tx["before"], tx["planned"]
    if inverse:
        source, target = target, source
    require(equivalent(read(b, tx), source), "MIDI changed since readback")
    wanted = {n["note_id"]: n for n in target["notes"]}
    patches = [{k: wanted[p["note_id"]][k] for k in p} for p in tx["spec"]["changes"]]
    clip = source["clip"]["$id"]
    reply = b.send_command(
        "clip_write_notes", dict(clip_path=f"id {clip}", mode="modify", notes=patches)
    )
    tx["owned"] = clip
    require(
        reply["modified"] == len(patches)
        and not reply.get("missing_ids")
        and equivalent(read(b, tx), target),
        "Live did not apply the complete note patch",
    )
