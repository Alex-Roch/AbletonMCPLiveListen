"""Copy whole Arrangement clips to later bars. Refuses anything it would cut or cover."""

import math

from MCP_Server import extended_tools as upstream

import edits
import track_ops
from bridge import CLIP, changes, settle
from listening import require

EPS = 1e-6
BATCH = 24


def inside(clips, span, label, measure):
    """Clips fully within the section, and those crossing an edge.

    Copying a crossing clip would truncate it, so the caller has to decide.
    """
    found, crossing = [], []
    for c in clips:
        if c["end_time"] <= span.start + EPS or c["start_time"] >= span.end - EPS:
            continue
        require(c["is_recording"] is False, f"Clip on {label} is recording")
        if c["start_time"] >= span.start - EPS and c["end_time"] <= span.end + EPS:
            found.append(c)
        else:
            crossing.append(
                f"'{c['name']}' on {label} (bars {c['start_time'] / measure + 1:g} to "
                f"{c['end_time'] / measure + 1:g})"
            )
    return found, crossing


def spans(clips):
    return [(c["start_time"], c["end_time"]) for c in clips]


def free(held, wanted):
    """Whether Live can place clips there. It would silently cut or replace others."""
    return all(
        end <= left + EPS or start >= right - EPS
        for start, end in held
        for left, right in wanted
    )


def read(b, track_id):
    clips = b.get(f"id {track_id} arrangement_clips", CLIP)
    track_ops.content(b, clips)
    for c in clips:
        settle(c, c["content"])
    return clips


def shape(clip):
    """What must match between a clip and its copy, wherever each one sits."""
    data = {
        k: v
        for k, v in track_ops.musical_data(clip).items()
        if k not in ("start_time", "end_time")
    }
    notes = data.get("content")
    if isinstance(notes, list):
        data["content"] = sorted(
            notes, key=lambda n: (n["start_time"], n["pitch"], n["duration"])
        )
    return data


def heard_until(clip, tempo):
    """Seconds into its file where an unwarped clip stops playing."""
    pitch = [clip["content"].get(k) for k in ("pitch_coarse", "pitch_fine")]
    if clip.get("looping") is not False or not all(
        type(n) in (int, float) for n in pitch
    ):
        return math.inf
    # Transposing unwarped audio changes its speed, as on a tape.
    speed = 2 ** ((pitch[0] + pitch[1] / 100) / 12)
    beats = clip["end_time"] - clip["start_time"]
    return max(clip["loop_start"], clip["start_marker"]) + beats * 60 / tempo * speed


def differences(source, copy, tempo):
    """What a copy changed, ignoring what Live does to unwarped audio.

    Its times are in seconds and get rounded. After a tempo change the stored
    end can also lie past the point where the clip stops in the Arrangement.
    Live trims that in a copy. Nobody hears it, so both ends only have to reach
    the audible part.
    """
    a, b = shape(source), shape(copy)
    if unwarped(source):
        for k in ("loop_start", "loop_end", "start_marker", "end_marker"):
            if math.isclose(a[k], b[k], rel_tol=1e-6, abs_tol=2e-5) or (
                k == "loop_end" and min(a[k], b[k]) >= heard_until(source, tempo) - 2e-5
            ):
                b[k] = a[k]
    return list(changes(a, b))


def unwarped(clip):
    content = clip["content"]
    return isinstance(content, dict) and content.get("warping") is False


def snapshot(b, spec):
    row = edits.at(b.get("live_set tracks", "name"), spec["track"])
    clips = read(b, row["$id"])
    by_id = {c["$id"]: c for c in clips}
    require(
        all(
            s["id"] in by_id
            and abs(by_id[s["id"]]["start_time"] - s["start"]) < EPS
            and abs(by_id[s["id"]]["end_time"] - s["end"]) < EPS
            for s in spec["sources"]
        ),
        "Source clips changed",
    )
    return dict(track=row, clips=clips)


def delete(b, track_id, ids):
    ids = list(reversed(ids))
    for i in range(0, len(ids), BATCH):
        chunk = ids[i : i + BATCH]
        result = b.send_command(
            "batch",
            dict(
                commands=[
                    upstream.op_call(
                        f"id {track_id}", "delete_clip", upstream.ref(f"id {c}")
                    )
                    for c in chunk
                ],
                stop_on_error=True,
            ),
        )
        require(
            len(result["results"]) == len(chunk)
            and all(r["status"] == "success" for r in result["results"]),
            "Live refused to remove a copied clip. Inspect the track",
        )


def duplicate(b, step):
    spec, before = step["spec"], step["before"]
    track = before["track"]["$id"]
    old = {c["$id"]: c for c in before["clips"]}
    tempo = b.song()["tempo"]
    jobs = [
        (s, s["start"] + shift) for shift in spec["shifts"] for s in spec["sources"]
    ]
    require(
        free(
            spans(before["clips"]),
            [(at, at + s["end"] - s["start"]) for s, at in jobs],
        ),
        "Another clip is in the way of the copies",
    )
    try:
        with upstream.playhead_put_back(), upstream.arms_put_back():
            for i in range(0, len(jobs), BATCH):
                result = b.send_command(
                    "batch",
                    dict(
                        commands=[
                            upstream.op_call(
                                f"id {track}",
                                "duplicate_clip_to_arrangement",
                                upstream.ref(f"id {s['id']}"),
                                float(at),
                            )
                            for s, at in jobs[i : i + BATCH]
                        ],
                        stop_on_error=True,
                    ),
                )
                require(
                    len(result["results"]) == len(jobs[i : i + BATCH])
                    and all(r["status"] == "success" for r in result["results"]),
                    "Live refused a clip copy",
                )
        now = read(b, track)
        new = [c for c in now if c["$id"] not in old]
        require(
            [c for c in now if c["$id"] in old] == before["clips"]
            and len(new) == len(jobs),
            "Existing clips changed during the copy",
        )
        for (s, at), c in zip(
            sorted(jobs, key=lambda j: j[1]),
            sorted(new, key=lambda c: c["start_time"]),
            strict=True,
        ):
            source = old[s["id"]]
            odd = differences(source, c, tempo)
            require(
                abs(c["start_time"] - at) < EPS
                and abs(c["end_time"] - at - (s["end"] - s["start"]))
                < (1e-4 if unwarped(source) else EPS)
                and not odd,
                f"Copy of '{source['name']}' does not match its source. "
                + "; ".join(odd[:3]),
            )
    except BaseException:
        # Leave nothing half-copied. Only clips that were not there before.
        created = [
            c["$id"]
            for c in b.get(f"id {track} arrangement_clips", CLIP)
            if c["$id"] not in old
        ]
        with upstream.playhead_put_back():
            delete(b, track, created)
        raise
    step["owned_clips"] = [c["$id"] for c in new]
    return new


def remove(b, step):
    before, track = step["before"], step["before"]["track"]["$id"]
    owned = set(step["owned_clips"])
    now = read(b, track)
    require(
        [c for c in now if c["$id"] in owned] == step["after"]
        and [c for c in now if c["$id"] not in owned] == before["clips"],
        "Copied clips or their neighbours changed. Inspect before rollback.",
    )
    with upstream.playhead_put_back():
        delete(b, track, step["owned_clips"])
    require(read(b, track) == before["clips"], "Check restored clips")
