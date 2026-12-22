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
    ("Eq8", "Output"): ("GlobalGain", -12, 12, "dB"),
    ("Eq8", "Scale"): ("Scale", -2, 2, "factor"),
    ("Chorus2", "Rate"): ("Rate", 0.101, 15, "Hz"),
    ("Chorus2", "Amount"): ("Amount", 0, 1, "fraction"),
    ("Chorus2", "Feedback"): ("Feedback", 0, 0.99, "fraction"),
    ("Chorus2", "HP Freq"): ("HighpassFrequency", 20, 2000, "Hz"),
    ("Chorus2", "Width"): ("Width", 0, 2, "factor"),
    ("Chorus2", "Warmth"): ("Warmth", 0, 1, "fraction"),
    ("Chorus2", "Output"): ("OutputGain", 0, 1, "linear amplitude, 1 = unity"),
    ("Chorus2", "Dry/Wet"): ("DryWet", 0, 1, "wet fraction"),
    ("MultibandDynamics", "Output"): ("OutputGain", -24, 24, "dB"),
    ("MultibandDynamics", "Amount"): ("GlobalAmount", 0, 1, "fraction"),
    ("MultibandDynamics", "Time Scaling"): ("GlobalTime", 0.1, 10, "factor"),
    ("MultibandDynamics", "Low-Mid Crossover"): ("SplitLowMid", 30, 3000, "Hz"),
    ("MultibandDynamics", "Mid-High Crossover"): ("SplitMidHigh", 301, 14999, "Hz"),
    # Tags, ranges and values below were matched between a saved Live 12.4 Set
    # and the open one. Gains stop at unity and Echo feedback below runaway.
    ("Echo", "Feedback"): ("Feedback", 0, 1, "fraction"),
    ("Echo", "Dry Wet"): ("DryWet", 0, 1, "wet fraction"),
    ("Echo", "Input Gain"): ("InputGain", -40, 0, "dB"),
    ("Echo", "Output"): ("OutputGain", 0, 1, "linear amplitude, 1 = unity"),
    ("Echo", "HP Freq"): ("Filter_HighPassFrequency", 20, 19999, "Hz"),
    ("Echo", "LP Freq"): ("Filter_LowPassFrequency", 20, 19999, "Hz"),
    ("Echo", "Dly < Mod"): ("Modulation_AmountDelay", 0, 1, "fraction"),
    ("Echo", "Flt < Mod"): ("Modulation_AmountFilter", 0, 1, "fraction"),
    ("Echo", "Reverb Level"): ("Reverb_Level", 0, 1, "fraction"),
    ("Echo", "Reverb Decay"): ("Reverb_Decay", 0, 1, "fraction"),
    ("Echo", "Noise Amt"): ("Noise_Amount", 0, 1, "fraction"),
    ("Echo", "Wobble Amt"): ("Wobble_Amount", 0, 1, "fraction"),
    ("Echo", "Stereo Width"): ("StereoWidth", 0, 2, "factor"),
    ("StereoGain", "Mid/Side Balance"): ("MidSideBalance", 0, 2, "0 mid to 2 side"),
    ("StereoGain", "Bass Freq"): ("BassMonoFrequency", 50, 500, "Hz"),
    ("AutoPan", "Amount"): ("Lfo/LfoAmount", 0, 1, "fraction"),
    ("AutoPan", "Frequency"): ("Lfo/Frequency", 0.0501, 90, "Hz"),
    ("GlueCompressor", "Threshold"): ("Threshold", -40, 0, "dB"),
    ("GlueCompressor", "Dry/Wet"): ("DryWet", 0, 1, "wet fraction"),
    ("Overdrive", "Filter Freq"): ("MidFreq", 50, 20000, "Hz"),
    ("Overdrive", "Drive"): ("Drive", 0, 100, "percent"),
    ("Overdrive", "Dry/Wet"): ("DryWet", 0, 100, "percent wet"),
    ("Overdrive", "Tone"): ("Tone", 0, 100, "percent"),
    ("Shifter", "Delay Feedback"): ("Delay_Feedback", 0, 1, "fraction"),
    ("Shifter", "Dry/Wet"): ("Global_DryWet", 0, 1, "wet fraction"),
}
for bank in "AB":
    for band in range(8):
        for label, tag, lo, hi, unit in [
            ("Frequency", "Freq", 10, 22000, "Hz"),
            ("Gain", "Gain", -15, 15, "dB"),
            ("Q", "Q", 0.1, 18, "Q"),
        ]:
            PARAMS["Eq8", f"{band + 1} {label} {bank}"] = (
                f"Bands.{band}/Parameter{bank}/{tag}",
                lo,
                hi,
                unit,
            )

for band in ("Low", "Mid", "High"):
    for label, tag, lo, hi, unit in [
        ("Output Gain", "Gain", -24, 24, "dB"),
        ("Input Gain", "InputGain", -24, 24, "dB"),
        ("Above Threshold", "AboveThreshold", -80, 0, "dB"),
        ("Below Threshold", "BelowThreshold", -80, 0, "dB"),
        ("Attack Time", "Attack", 0.1, 5000, "ms"),
        ("Release Time", "Release", 0.1, 5000, "ms"),
    ]:
        PARAMS["MultibandDynamics", f"{label} ({band})"] = (tag + band, lo, hi, unit)

RACKS = {
    "AudioEffectGroupDevice",
    "InstrumentGroupDevice",
    "MidiEffectGroupDevice",
    "DrumGroupDevice",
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


def field(node, key):
    child = node.find(key)
    return child.get("Value", "") if child is not None else ""


def resolve(d, name, original):
    if d.tag == "PluginDevice":
        desc = d.find("PluginDesc")
        require(
            desc is not None
            and len(desc) == 1
            and desc[0].tag in {"Vst3PluginInfo", "VstPluginInfo"}
            and field(desc[0], "IsPlaceholderDevice") != "true",
            "Unsupported or missing plug-in",
        )
        plugin = field(desc[0], "Name") or field(desc[0], "PlugName")
        slots = [
            s
            for s in d.findall("ParameterList/PluginFloatParameter")
            if field(s, "ParameterName").strip()
        ]
        matches = [s for s in slots if field(s, "ParameterName") == name]
        require(
            plugin and len(matches) == 1, "Missing or ambiguous configured parameter"
        )
        slot = matches[0]
        pid = field(slot, "ParameterId")
        require(
            pid.isdecimal()
            and sum(field(s, "ParameterId") == pid for s in slots) == 1
            and field(slot, "ParameterIdFlankBool") != "true",
            "Invalid or ambiguous plug-in parameter ID",
        )
        try:
            low, high = [
                float(field(slot, "LastUserRange/" + k)) for k in ("First", "Last")
            ]
            inner = [
                float(field(slot, "LastInternalRange/" + k)) for k in ("First", "Last")
            ]
        except ValueError:
            raise RuntimeError("Missing plug-in range") from None
        require(
            isfinite(low) and isfinite(high) and low < high and inner == [0, 1],
            "Unsupported plug-in range",
        )
        return (
            slot.find("ParameterValue"),
            low,
            high,
            "plug-in saved units",
            dict(plugin=plugin, plugin_id=pid, format=desc[0].tag),
        )
    if d.tag in RACKS:
        for number in range(16):
            if original == f"Macro {number + 1}":
                return (
                    d.find(f"MacroControls.{number}"),
                    0,
                    127,
                    "macro",
                    dict(original=original),
                )
    require(
        (d.tag, name) in PARAMS,
        "No verified saved units for this control. Map it to a Rack Macro to automate it",
    )
    tag, low, high, unit = PARAMS[d.tag, name]
    return d.find(tag), low, high, unit, {}


def lookup(t, d, name, original=None):
    node, low, high, unit, extra = resolve(d, name, original)
    require(node is not None, "Missing control")
    target = node.find("AutomationTarget")
    manual = node.find("Manual")
    require(manual is not None and target is not None, "No saved automation target")
    ident = target.attrib["Id"]
    require(
        ident.isdecimal()
        and sum(x.get("Id") == ident for x in t.iter("AutomationTarget")) == 1,
        "Ambiguous automation target",
    )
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
            **extra,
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
    box, lane, meta = lookup(t, d, spec["name"], spec.get("original"))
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
    _, updated, _ = lookup(
        *locate(check, spec["track"], spec["device"]),
        spec["name"],
        spec.get("original"),
    )
    require(
        [n.attrib for n in events(updated)] == [n.attrib for n in dest],
        "Breakpoint round-trip failed",
    )
    return result, meta
