"""Beat-addressed edits to a NEW Live 12.4 Set only. Never write the active file."""

from copy import deepcopy
import gzip
import hashlib
from math import isfinite
import xml.etree.ElementTree as ET
from xml.parsers import expat

from listening import require

# Stored values, not necessarily the normalized values returned by Live's LOM.
PARAMS = {
    ("StereoGain", "Output"): ("Gain", 0, 1, "linear amplitude, 1 = unity"),
    ("StereoGain", "Balance"): ("Balance", -1, 1, "left -1 to right 1"),
    ("Reverb", "Dry/Wet"): ("MixDirect", 0, 1, "wet fraction"),
    ("Reverb", "Decay Time"): ("DecayTime", 200, 60000, "milliseconds"),
    ("Reverb", "Stereo Image"): ("StereoSeparation", 0, 120, "percent"),
    ("Reverb", "Room Size"): ("RoomSize", 10, 200, "percent"),
    ("Reverb", "Predelay"): ("PreDelay", 1, 200, "milliseconds"),
    ("Operator", "Filter Freq"): ("Filter/Frequency", 30, 18000, "Hz"),
    ("Operator", "Filter Res"): ("Filter/Resonance", 0, 0.7, "fraction"),
}
MAX_XML = 128 * 1024**2


def read(path):
    with gzip.open(path, "rb") as f:
        data = f.read(MAX_XML + 1)
    require(
        len(data) <= MAX_XML and b"<!DOCTYPE" not in data and b"\0" not in data,
        "Unsupported Set format or size",
    )
    root = ET.fromstring(data)
    require(
        root.get("Creator", "").split(".")[:2] == ["Ableton Live 12", "4"]
        and root.tag == "Ableton",
        "Only Live 12.4 saved Sets are supported",
    )
    return data, root


def locate(root, track, device):
    tracks = [
        n
        for n in root.find("LiveSet/Tracks")
        if n.tag in ("MidiTrack", "AudioTrack", "GroupTrack")
    ]
    require(0 <= track < len(tracks), "Unknown track")
    t = tracks[track]
    chain = t.find("DeviceChain/DeviceChain/Devices")
    require(chain is not None and 0 <= device < len(chain), "Unknown device")
    return t, chain[device]


def lookup(t, d, name):
    require((d.tag, name) in PARAMS, "Choose a supported device control")
    tag, low, high, unit = PARAMS[d.tag, name]
    target = d.find(tag + "/AutomationTarget")
    manual = d.find(tag + "/Manual")
    require(manual is not None and target is not None, "No saved automation target")
    ident = target.attrib["Id"]
    container = t.find("AutomationEnvelopes/Envelopes")
    require(container is not None, "Missing track envelopes")
    found = [
        e for e in container if e.find("EnvelopeTarget/PointeeId").get("Value") == ident
    ]
    require(len(found) <= 1, "Ambiguous lane")
    lane = found[0] if found else None
    return (
        container,
        lane,
        dict(
            target=ident,
            manual=float(manual.attrib["Value"]),
            name=name,
            low=low,
            high=high,
            unit=unit,
            automated=bool(found),
        ),
    )


def events(lane):
    nodes = lane.find("Automation/Events")
    require(
        nodes is not None
        and len(nodes) > 0
        and all(
            x.tag == "FloatEvent" and set(x.attrib) == {"Id", "Time", "Value"}
            for x in nodes
        )
        and not any(x.get("Value") == "true" for x in lane.iter("IsTransformPending")),
        "Only linear, committed float envelopes can be changed",
    )
    times = [float(x.attrib["Time"]) for x in nodes]
    require(times == sorted(times) and times[0] < 0, "Invalid automation timeline")
    return nodes


def lane_hash(root):
    return hashlib.sha256(
        b"".join(ET.tostring(x) for x in root.iter("AutomationEnvelopes"))
    ).hexdigest()


def splice(data, root, node, new):
    # Preserve all unrelated bytes, including plug-in state and other envelopes.
    elements = iter(root.iter())
    parser = expat.ParserCreate()
    loc = []
    stack = []

    def opened(tag, attrs):
        obj = next(elements)
        require(obj.tag == tag, "Unexpected XML tree")
        stack.append(obj)
        if obj is node:
            loc.append(parser.CurrentByteIndex)

    def closed(tag):
        if stack.pop() is node:
            pos = parser.CurrentByteIndex
            # Expat reports the byte *after* a self-closing element, but
            # the first byte of a separate end tag on a nonempty element.
            opening = data[loc[0] : data.index(b">", loc[0]) + 1]
            if not opening.endswith(b"/>"):
                require(data[pos : pos + 2] == b"</", "Missing end tag")
                pos = data.index(b">", pos) + 1
            loc.append(pos)

    parser.StartElementHandler = opened
    parser.EndElementHandler = closed
    parser.Parse(data, True)
    start, end = loc
    new.tail = None
    return data[:start] + ET.tostring(new, encoding="utf-8") + data[end:]


def boundary(nodes, at, fallback):
    if nodes is None:
        return fallback
    left = [n for n in nodes if float(n.get("Time")) < at]
    right = [n for n in nodes if float(n.get("Time")) > at]
    exact = [n for n in nodes if float(n.get("Time")) == at]
    require(len(exact) <= 1, "Choose a boundary away from a vertical step")
    if exact:
        return float(exact[0].get("Value"))
    last = left[-1]
    value = float(last.get("Value"))
    if not right or float(last.get("Time")) < 0:
        return value
    nxt = right[0]
    ratio = (at - float(last.get("Time"))) / (
        float(nxt.get("Time")) - float(last.get("Time"))
    )
    return value + ratio * (float(nxt.get("Value")) - value)


def patch(data, root, spec, span):
    t, d = locate(root, spec["track"], spec["device"])
    box, lane, meta = lookup(t, d, spec["name"])
    points = spec["points"]
    length = span.end - span.start
    require(
        2 <= len(points) <= 256
        and points[0]["time"] == 0
        and points[-1]["time"] == length,
        "Start at beat zero and end at the audition length",
    )
    last = -1
    for p in points:
        x, y = p["time"], p["value"]
        require(
            isfinite(x)
            and isfinite(y)
            and x - last >= 1 / 960 - 1e-10
            and meta["low"] <= y <= meta["high"],
            "Unordered, too close or out-of-range breakpoints",
        )
        last = x
    old = events(lane) if lane is not None else None
    for point, at in ((points[0], span.start), (points[-1], span.end)):
        require(
            abs(point["value"] - boundary(old, at, meta["manual"])) < 1e-6,
            "Match the previous envelope at both window edges",
        )
    if lane is None:
        original = box
        replacement = deepcopy(box)
        ident = max([int(e.get("Id")) for e in box], default=-1) + 1
        new = ET.SubElement(replacement, "AutomationEnvelope", Id=str(ident))
        ET.SubElement(
            ET.SubElement(new, "EnvelopeTarget"), "PointeeId", Value=meta["target"]
        )
        auto = ET.SubElement(new, "Automation")
        dest = ET.SubElement(auto, "Events")
        ET.SubElement(
            dest, "FloatEvent", Id="1", Time="-63072000", Value=str(meta["manual"])
        )
        view = ET.SubElement(auto, "AutomationTransformViewState")
        ET.SubElement(view, "IsTransformPending", Value="false")
        ET.SubElement(view, "TimeAndValueTransforms")
    else:
        original = old
        replacement = dest = deepcopy(old)
    next_id = max(int(n.attrib["Id"]) for n in dest) + 1
    future = [x for x in dest if float(x.get("Time")) > span.end]
    dest[:] = [x for x in dest if float(x.get("Time")) < span.start]
    for i, p in enumerate(points):
        ET.SubElement(
            dest,
            "FloatEvent",
            Id=str(next_id + i),
            Time=str(span.start + p["time"]),
            Value=str(p["value"]),
        )
    dest.extend(future)
    result = splice(data, root, original, replacement)
    check = ET.fromstring(result)
    _, updated, _ = lookup(*locate(check, spec["track"], spec["device"]), spec["name"])
    require(
        [n.attrib for n in events(updated)] == [n.attrib for n in dest],
        "Breakpoint round-trip failed",
    )
    return result, meta
