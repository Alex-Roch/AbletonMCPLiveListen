"""Editable, local audio regions on a new Arrangement track or a scoped clip edit.

Clip controls adapted from wstierhout/ableton-live-mcp 530e8e6
(tools/clips.py and Remote Script _set_clip_audio, see WSTIERHOUT-LICENSE.txt).
Use the existing CanArslanDev bridge for ALL Live operations.
"""

import hashlib
from pathlib import Path
import shutil
from typing import Literal
import soundfile as sf
from pydantic import BaseModel, ConfigDict, Field
from MCP_Server import extended_tools as live
from listening import require
from bridge import CLIP

Mode = Literal["beats", "tones", "texture", "re_pitch", "complex", "complex_pro"]
MODES = {k: v for k, v in live.WARP_MODES.items() if k not in ("rex", "repitch")}
FIELDS = (
    CLIP
    + " file_path sample_length sample_rate gain pitch_coarse pitch_fine warping warp_mode"
)
TOL = 0.0001
MAX_BYTES = 128 * 1024**2


class Region(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    path: str
    at: float = Field(ge=0)
    in_seconds: float = Field(default=0, ge=0)
    out_seconds: float | None = Field(default=None, gt=0)
    warp: Mode | None = None
    beats: float | None = Field(default=None, gt=0)
    semitones: int = Field(default=0, ge=-48, le=48, strict=True)
    cents: int = Field(default=0, ge=-50, le=49, strict=True)
    gain: float = Field(default=0.4, ge=0, le=1)


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    warp: Mode | None = None
    semitones: int | None = Field(default=None, ge=-48, le=48, strict=True)
    cents: int | None = Field(default=None, ge=-50, le=49, strict=True)
    gain: float | None = Field(default=None, ge=0, le=1)
    trim_start: float = Field(default=0, ge=0)
    trim_end: float = Field(default=0, ge=0)


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def source(path):
    p = Path(path)
    require(
        p.is_absolute()
        and not p.drive.startswith("\\\\")
        and p.suffix.lower() in (".wav", ".aif", ".aiff", ".flac")
        and p.is_file()
        and p.resolve() == p
        and p.stat().st_size <= MAX_BYTES,
        "Use an absolute local WAV/AIFF/FLAC path up to 128 MiB",
    )
    info = sf.info(p)
    require(
        info.format in ("WAV", "WAVEX", "AIFF", "FLAC")
        and info.channels in (1, 2)
        and 8000 <= info.samplerate <= 192000
        and info.frames > 0,
        "Need mono/stereo audio at 8–192 kHz",
    )
    return dict(
        path=str(p),
        seconds=info.duration,
        rate=info.samplerate,
        frames=info.frames,
        channels=info.channels,
        sha256=sha(p),
        size=p.stat().st_size,
    )


def imported(parent, src):
    # Live may create .asd files. Never give the artist's source path to Live.
    folder = parent / "Samples" / "Imported" / "Glass Steps"
    require(folder.resolve() == folder, "Linked media folder")
    folder.mkdir(exist_ok=True, parents=True)
    p = Path(src["path"])
    dest = folder / (src["sha256"][:20] + p.suffix.lower())
    require(dest.resolve() == dest, "Unexpected sample destination")
    if not dest.exists():
        require(
            sum(x.stat().st_size for x in folder.iterdir() if x.is_file()) + src["size"]
            <= 512 * 1024**2,
            "Imported sample budget reached",
        )
        with p.open("rb") as f, dest.open("xb") as out:
            shutil.copyfileobj(f, out)
    require(
        dest.stat().st_nlink == 1 and sha(dest) == src["sha256"],
        "Changed project sample",
    )
    return str(dest)


def plan(spec, span):
    require(
        1 <= len(spec["regions"]) <= 32 and 0 < len(spec["name"].strip()) <= 64,
        "Use a short track name and 1–32 regions",
    )
    files = {}
    result = []
    end = span.start
    for row in sorted(spec["regions"], key=lambda x: x["at"]):
        r = Region.model_validate(row)
        if r.path not in files:
            files[r.path] = source(r.path)
            require(
                sum(f["size"] for f in files.values()) <= MAX_BYTES,
                "Use up to 128 MiB of unique samples",
            )
        src = files[r.path]
        stop = src["seconds"] if r.out_seconds is None else r.out_seconds
        seconds = stop - r.in_seconds
        require(
            stop <= src["seconds"] + 1e-8 and seconds >= 0.005,
            "Trim exceeds file or is shorter than 5 ms",
        )
        require(r.warp or r.beats is None, "Set a warp mode to stretch audio")
        require(
            r.warp != "re_pitch" or not (r.semitones or r.cents),
            "Re-Pitch follows speed, choose another mode to transpose",
        )
        speed = 1 if r.warp else 2 ** ((r.semitones + r.cents / 100) / 12)
        length = r.beats or seconds * span.bpm / 60 / speed
        scale = length / seconds if r.warp else 1
        start = span.start + r.at
        require(
            start >= end - 1e-8
            and length >= 1 / 960
            and start + length <= span.end + 1e-8,
            "Overlapping regions or outside audition",
        )
        end = start + length
        result.append(
            dict(
                start=start,
                end=end,
                left=r.in_seconds * scale,
                right=stop * scale,
                full=src["seconds"] * scale,
                region=r.model_dump(),
            )
        )
    return dict(files=files, events=result, measure=span.measure)


def ref(row):
    return "id " + str(row["$id"])


def rows(b, t):
    return b.get(ref(t) + " arrangement_clips", FIELDS)


def markers(b, p):
    return b.get(p + " warp_markers", "beat_time sample_time")


def inspect(b, track, clip):
    require(track >= 0 and clip >= 0, "Use zero-based track and clip indices")
    t = b.get(f"live_set tracks {track}", "name has_audio_input has_midi_input")
    require(
        t["has_audio_input"] is True and t["has_midi_input"] is False,
        "Choose an audio track",
    )
    clips = rows(b, t)
    require(clip < len(clips), "No such Arrangement clip")
    c = clips[clip]
    require(
        c["is_midi_clip"] is False and c["is_recording"] is False,
        "Need a recorded audio clip",
    )
    return dict(
        track=t,
        clip=c,
        others=clips[:clip] + clips[clip + 1 :],
        markers=markers(b, ref(c)) if c["warping"] else [],
    )


def controls(r):
    result = {}
    for k, field in (
        ("gain", "gain"),
        ("semitones", "pitch_coarse"),
        ("cents", "pitch_fine"),
    ):
        if r.get(k) is not None:
            result[field] = r[k]
    if r.get("warp"):
        result["warp_mode"] = MODES[r["warp"]]
    return result


def match(actual, wanted):
    return all(
        k in actual
        and (
            abs(actual[k] - v) <= TOL
            if type(v) is float and type(actual[k]) in (int, float)
            else actual[k] == v
        )
        for k, v in wanted.items()
    )


def bounds(left, right):
    return dict(loop_start=left, start_marker=left, loop_end=right, end_marker=right)


def write(b, p, props):
    ops = [live.op_set(p, k, v) for k, v in props.items()]
    result = b.send_command("batch", dict(commands=ops, stop_on_error=True))
    require(
        not result["failed"] and len(result["results"]) == len(ops),
        "Audio property update failed: "
        + str(result["results"][-1].get("message", "")),
    )


def arrange(b, tx, t):
    old = tx["before"]
    paths = {k: imported(b.expected.parent, f) for k, f in old["files"].items()}
    tx["audio_ids"] = []
    tx["expected_audio"] = []
    for event in old["events"]:
        r = event["region"]
        file = paths[r["path"]]
        clip = b.send_command(
            "lom_call",
            dict(path=ref(t), method="create_audio_clip", args=[file, event["start"]]),
        )["result"]
        tx["audio_ids"].append(clip["$id"])
        p = ref(clip)
        c = b.get(p, FIELDS)
        require(c["file_path"] == file and not c["is_midi_clip"], "Wrong file loaded")
        write(b, p, dict(looping=False))
        if r["warp"]:
            if not c["warping"]:
                write(b, p, dict(warping=True))
            m = markers(b, p)
            if len(m) >= 3:
                report = live.fit_audio_clip(p, True, event["full"] / old["measure"])
                require(
                    not report.get("errors"),
                    "Live could not fit the file to the chosen beat length",
                )
            rate = event["full"] / old["files"][r["path"]]["seconds"]
            m = markers(b, p)
            # Live appends a shadow point 1/32 beat past the last anchor.
            # It retains its own slope when the end anchor moves.
            anchors = m[:-1] if len(m) >= 3 else m
            require(
                len(anchors) >= 2
                and all(
                    abs(x["sample_time"] * rate - x["beat_time"]) < TOL for x in anchors
                ),
                "Live supplied no usable linear warp map. Use a different sample or omit beats.",
            )
        elif c["warping"]:
            write(b, p, dict(warping=False))
        props = dict(
            name=Path(r["path"]).stem[:60],
            **controls(r),
            **bounds(event["left"], event["right"]),
        )
        write(b, p, props)
        expected = dict(
            props,
            **{"$id": clip["$id"]},
            file_path=file,
            warping=bool(r["warp"]),
            looping=False,
            start_time=event["start"],
            end_time=event["end"],
            muted=False,
        )
        tx["expected_audio"].append(expected)
        require(
            match(b.get(p, FIELDS), expected),
            "Live changed audio placement, trim or pitch",
        )


def sequence_readback(b, tx, t):
    clips = rows(b, t)
    require(
        len(clips) == len(tx["expected_audio"])
        and all(match(a, w) for a, w in zip(clips, tx["expected_audio"], strict=True)),
        "Sequence changed",
    )
    checked = set()
    for c, event in zip(clips, tx["before"]["events"], strict=True):
        path = c["file_path"]
        if path in checked:
            continue
        require(
            sha(Path(path)) == tx["before"]["files"][event["region"]["path"]]["sha256"],
            "Sample changed",
        )
        checked.add(path)
    return dict(
        track=t,
        clips=clips,
        markers=[markers(b, ref(c)) if c["warping"] else [] for c in clips],
    )


def edit_plan(b, spec, span):
    info = inspect(b, spec["track"], spec["clip"])
    c = info["clip"]
    require(
        c["$id"] == spec["clip_id"]
        and not c["muted"]
        and c["start_time"] >= span.start - TOL
        and c["end_time"] <= span.end + TOL,
        "Choose the current audible clip and include its full span",
    )
    patch = Patch.model_validate(spec["patch"])
    props = controls(patch.model_dump())
    require(
        c["warping"]
        or not ({"warp_mode", "pitch_coarse", "pitch_fine"} & props.keys()),
        "Use a new sequence for speed changes on unwarped audio",
    )
    if props.get("warp_mode", c["warp_mode"]) == MODES["re_pitch"]:
        require(
            not ({"pitch_coarse", "pitch_fine"} & props.keys()),
            "Re-Pitch follows speed",
        )
    if patch.trim_start or patch.trim_end:
        require(
            not c["looping"]
            and c["warping"]
            and match(c, bounds(c["loop_start"], c["loop_end"]))
            and abs(c["end_time"] - c["start_time"] - c["loop_end"] + c["loop_start"])
            < TOL,
            "Trim only single-pass warped clips with matching markers",
        )
        left = c["loop_start"] + patch.trim_start
        right = c["loop_end"] - patch.trim_end
        require(right - left >= 1 / 960, "Trim would empty the clip")
        props.update(bounds(left, right))
    require(not match(c, props), "No audible property change requested")
    info["changes"] = props
    return info


def change(b, tx, inverse=False):
    before = tx["before"]
    clip = before["clip"]
    current = inspect(b, tx["spec"]["track"], tx["spec"]["clip"])
    require(
        current["clip"]["$id"] == clip["$id"]
        and current["others"] == before["others"]
        and current["markers"] == before["markers"],
        "Changed clip or neighbors",
    )
    props = before["changes"]
    if inverse:
        require(
            all(
                match(current["clip"], {k: v}) or match(current["clip"], {k: clip[k]})
                for k, v in props.items()
            ),
            "Unexpected audio changes",
        )
        props = {k: clip[k] for k in props}
    else:
        require(current["clip"] == clip, "Clip changed before edit")
        tx["owned"] = clip["$id"]
    write(b, ref(clip), props)
    if inverse:
        require(
            inspect(b, tx["spec"]["track"], tx["spec"]["clip"])["clip"] == clip,
            "Audio inverse failed",
        )


def edit_readback(b, tx):
    info = inspect(b, tx["spec"]["track"], tx["spec"]["clip"])
    before = tx["before"]
    c = before["clip"]
    p = tx["spec"]["patch"]
    expected = {
        **c,
        **before["changes"],
        "end_time": c["end_time"] - p["trim_start"] - p["trim_end"],
    }
    require(
        match(info["clip"], expected)
        and info["others"] == before["others"]
        and info["markers"] == before["markers"],
        "Audio readback or neighbor mismatch",
    )
    return info
