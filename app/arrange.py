"""Copy whole Arrangement clips to later bars. Refuses anything it would cut or cover."""

import math

from MCP_Server import extended_tools as upstream

import edits
import track_ops
from bridge import CLIP, settle
from listening import require

EPS = 1e-6
BATCH = 24


def inside(clips, span, label, measure):
    """Clips fully within the section. A clip crossing an edge would be truncated."""
    found = []
    for c in clips:
        if c["end_time"] <= span.start + EPS or c["start_time"] >= span.end - EPS:
            continue
        require(
            c["start_time"] >= span.start - EPS and c["end_time"] <= span.end + EPS,
            f"Clip '{c['name']}' on {label} spans bars {c['start_time'] / measure + 1:g} to "
            f"{c['end_time'] / measure + 1:g} and crosses the section edge. "
            "Widen the section to include it or leave that track out.",
        )
        require(c["is_recording"] is False, f"Clip on {label} is recording")
        found.append(c)
    return found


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


def alike(source, copy):
    """Equal content. Live rounds the times of unwarped audio, held in seconds."""
    a, b = shape(source), shape(copy)
    if unwarped(source):
        for k in ("loop_start", "loop_end", "start_marker", "end_marker"):
            x, y = a.pop(k), b.pop(k)
            if not math.isclose(x, y, rel_tol=1e-6, abs_tol=2e-5):
                return False
    return a == b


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
    jobs = [
        (s, s["start"] + shift) for shift in spec["shifts"] for s in spec["sources"]
    ]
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
            require(
                abs(c["start_time"] - at) < EPS
                and abs(c["end_time"] - at - (s["end"] - s["start"]))
                < (1e-4 if unwarped(source) else EPS)
                and alike(source, c),
                f"Copy of '{source['name']}' does not match its source",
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
