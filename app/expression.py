"""Live 12.4 clip pitch bend and per-note expression in a sibling Set."""

from copy import deepcopy
from math import isfinite
import xml.etree.ElementTree as ET
import envelopes as env
from listening import require

CC = {"pitch": "-2", "pressure": "-1", "slide": "74"}


def locate(root, i, j):
    tracks = [
        n
        for n in root.find("LiveSet/Tracks")
        if n.tag in ("MidiTrack", "AudioTrack", "GroupTrack")
    ]
    require(
        0 <= i < len(tracks) and tracks[i].tag == "MidiTrack", "Choose a MIDI track"
    )
    t = tracks[i]
    seq = t.find("DeviceChain/MainSequencer")
    clips = seq.findall("ClipTimeable/ArrangerAutomation/Events/MidiClip")
    require(0 <= j < len(clips), "Unknown Arrangement clip")
    c = clips[j]
    target = seq.find("MidiControllers/ControllerTargets.0")
    require(
        target is not None and target.get("Id", "").isdecimal(),
        "Missing pitch bend target",
    )
    return t, c, target.get("Id")


def lanes(c, target):
    channel = c.find("Envelopes/Envelopes")
    mpe = c.find("Notes/PerNoteEventStore/EventLists")
    require(channel is not None and mpe is not None, "Unsupported MIDI clip layout")
    return channel, mpe


def check(b, root, spec):
    i, j = spec["track"], spec["clip"]
    t, c, target = locate(root, i, j)
    live = b.notes(i, j)
    clip = live["clip"]
    start, end = [float(env.field(c, k)) for k in ("CurrentStart", "CurrentEnd")]
    require(
        env.field(t, "Name/EffectiveName") == live["track"]["name"]
        and env.field(c, "Name") == clip["name"]
        and not clip["muted"]
        and not clip["is_recording"]
        and abs(start - clip["start_time"]) < 1e-6
        and abs(end - clip["end_time"]) < 1e-6
        and clip["start_marker"] == 0
        and float(env.field(c, "Loop/LoopStart")) == 0
        and float(env.field(c, "Loop/StartRelative")) == 0
        and (
            not clip["looping"]
            or (clip["loop_start"] == 0 and clip["loop_end"] >= end - start - 1e-6)
        ),
        "Save a playing, untrimmed, single-pass clip first",
    )
    notes = {n["note_id"]: n for n in live["notes"]}
    seen = set()
    for key in c.findall("Notes/KeyTracks/KeyTrack"):
        for e in key.findall("Notes/MidiNoteEvent"):
            ident = int(e.get("NoteId"))
            n = notes.get(ident)
            require(
                ident not in seen
                and n
                and n["pitch"] == int(env.field(key, "MidiKey"))
                and all(
                    abs(n[k] - float(e.get(field, default))) < 1e-5
                    for k, field, default in [
                        ("start_time", "Time", "0"),
                        ("duration", "Duration", "0"),
                        ("velocity", "Velocity", "100"),
                        ("release_velocity", "OffVelocity", "64"),
                        ("probability", "Probability", "1"),
                        ("velocity_deviation", "VelocityDeviation", "0"),
                    ]
                )
                and n["mute"] == (e.get("IsEnabled", "true") == "false"),
                "Saved and live MIDI differ",
            )
            seen.add(ident)
    require(
        seen == notes.keys() and len(seen) == len(live["notes"]),
        "Save MIDI changes first",
    )
    ch, mpe = lanes(c, target)
    return dict(
        start=start,
        end=end,
        clip=clip["name"],
        target=target,
        channel=any(env.field(n, "EnvelopeTarget/PointeeId") == target for n in ch),
        occupied=[dict(note_id=int(n.get("NoteId")), cc=n.get("CC")) for n in mpe],
        notes=sorted(notes.values(), key=lambda n: n["note_id"]),
    )


def curves(root, track, clip):
    """Stored event positions only. Existing curved segments retain their shapes."""
    _, c, target = locate(root, track, clip)
    ch, mpe = lanes(c, target)
    names = {v: k for k, v in CC.items()}
    result = []
    for n in ch:
        if env.field(n, "EnvelopeTarget/PointeeId") == target:
            points = [
                dict(time=float(e.get("Time")), value=float(e.get("Value")) / 8192)
                for e in n.findall("Automation/Events/FloatEvent")
                if float(e.get("Time")) >= 0
            ]
            result.append(
                dict(dimension="bend", points=points[:256], count=len(points))
            )
    for lane in mpe:
        kind = names.get(lane.get("CC"))
        if kind:
            scale = 8192 / 48 if kind == "pitch" else 127
            events = lane.findall("Events/PerNoteEvent")
            result.append(
                dict(
                    dimension=kind,
                    note_id=int(lane.get("NoteId")),
                    count=len(events),
                    points=[
                        dict(
                            time=float(e.get("TimeOffset")),
                            value=float(e.get("Value")) / scale,
                        )
                        for e in events[:256]
                    ],
                )
            )
    return result


def patch(data, root, spec, span):
    t, c, target = locate(root, spec["track"], spec["clip"])
    ch, mpe = lanes(c, target)
    kind = spec["dimension"]
    points = spec["points"]
    start = float(env.field(c, "CurrentStart"))
    length = float(env.field(c, "CurrentEnd")) - start
    note = spec.get("note_id")
    is_channel = kind == "bend"
    require(2 <= len(points) <= 256 and (is_channel or kind in CC), "Unsupported curve")
    if is_channel:
        require(
            note is None
            and not any(env.field(e, "EnvelopeTarget/PointeeId") == target for e in ch),
            "Choose a clip without an existing pitch bend lane and omit note_id",
        )
        source = ch
        low, high = -1, 1
        scale = 8192
    else:
        hits = [
            n
            for n in c.findall("Notes/KeyTracks/KeyTrack/Notes/MidiNoteEvent")
            if int(n.get("NoteId")) == note
        ]
        require(
            len(hits) == 1 and hits[0].get("IsEnabled", "true") == "true",
            "Select one sounding note",
        )
        require(
            not any(
                int(n.get("NoteId")) == note and n.get("CC") == CC[kind] for n in mpe
            ),
            "Existing expression protected",
        )
        offset = float(hits[0].get("Time", "0"))
        duration = float(hits[0].get("Duration"))
        require(
            0 <= offset
            and offset + duration <= length + 1e-6
            and points[0]["time"] == 0
            and span.start <= start + offset
            and start + offset + duration <= span.end + 1e-6,
            "Audition the entire note from offset zero",
        )
        start += offset
        length = duration
        source = mpe
        low, high, scale = (-48, 48, 8192 / 48) if kind == "pitch" else (0, 1, 127)
    if kind in ("bend", "pitch"):
        require(
            points[0]["value"] == points[-1]["value"] == 0,
            "Return bend to center at both ends",
        )
    dest = deepcopy(source)
    ident = str(max((int(x.get("Id")) for x in source), default=-1) + 1)
    if is_channel:
        lane = ET.SubElement(dest, "ClipEnvelope", Id=ident)
        ET.SubElement(ET.SubElement(lane, "EnvelopeTarget"), "PointeeId", Value=target)
        auto = ET.SubElement(lane, "Automation")
        events = ET.SubElement(auto, "Events")
        ET.SubElement(events, "FloatEvent", Id="1", Time="-63072000", Value="0")
        view = ET.SubElement(auto, "AutomationTransformViewState")
        ET.SubElement(view, "IsTransformPending", Value="false")
        ET.SubElement(view, "TimeAndValueTransforms")
    else:
        lane = ET.SubElement(
            dest, "PerNoteEventList", Id=ident, NoteId=str(note), CC=CC[kind]
        )
        events = ET.SubElement(lane, "Events")
    last = -1
    for i, p in enumerate(points):
        x, y = p["time"], p["value"]
        require(
            isfinite(x)
            and isfinite(y)
            and low <= y <= high
            and 0 <= x <= length + 1e-6
            and x - last >= 1 / 960 - 1e-10
            and span.start <= start + x <= span.end + 1e-6,
            "Invalid expression time, spacing or value",
        )
        last = x
        v = str(min(8191, y * scale))
        if is_channel:
            ET.SubElement(events, "FloatEvent", Id=str(i + 2), Time=str(x), Value=v)
        else:
            ET.SubElement(
                events, "PerNoteEvent", TimeOffset=str(min(x, length)), Value=v
            )
    result = env.splice(data, root, source, dest)
    _, updated, _ = locate(ET.fromstring(result), spec["track"], spec["clip"])
    actual = lanes(updated, target)[0 if is_channel else 1][-1]
    require(
        ET.tostring(actual).strip() == ET.tostring(lane).strip(),
        "Expression round-trip failed",
    )
    return result
