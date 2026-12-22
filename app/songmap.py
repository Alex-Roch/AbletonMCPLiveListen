"""What plays where, read from the saved Set. Never writes and needs no playback."""

import math
import re
from collections import Counter

import handover
from handover import ROUTE, label, line, silent, value, within
from listening import require

BLOCK = 4  # bars per block when looking for sections
SECTIONS = 16
RANGES = 8
CHANGE = 0.25  # share of layers that must change to start a section
TAPS = dict(PreFxOut="Pre FX", PostFxOut="Post FX", TrackOut="Post Mixer")
SNARE = {38, 39, 40}
KICK = {35, 36}


def word(text):
    return re.compile(rf"(?<![a-z])(?:{text})", re.I)


ROLES = [
    ("kick", word("kick|bass ?drum|bd(?![a-z])")),
    ("snare", word("snare|clap")),
    (
        "hats",
        word("hats?(?![a-z])|hi-?hats?|open ?hat|cymbal|crash|ride(?!r)|shaker|tamb"),
    ),
    ("drums", word("drum|break|beat|kit|perc|toms?(?![a-z])|rim|stick|stomp|conga")),
    ("sub", word("sub(?![a-z])|808")),
    ("bass", word("bass|reese")),
    ("vocal", word("voc|vox|voice|choir|acapella")),
    ("pad", word("pad|string|atmos|ambien|drone|texture")),
    ("lead", word("lead|melod|hook|pluck|arp|bell|pizz|violin|flute|sax|guitar")),
    ("keys", word("piano|keys|rhodes|organ|chord|stab")),
    ("fx", word("fx|riser|impact|sweep|noise|foley|uplift|downlift|reverse")),
]


def role(*texts):
    """Probable role from the first text that says something."""
    for text in texts:
        for name, pattern in ROLES:
            if text and pattern.search(text):
                return name
    return ""


def events(track):
    """The Arrangement clips that can sound, as saved."""
    chain = track["node"].find("DeviceChain/MainSequencer")
    if chain is None:
        return []
    for path in ("ClipTimeable", "Sample"):
        found = chain.find(path + "/ArrangerAutomation/Events")
        if found is not None:
            return [
                c
                for c in found
                if c.tag in ("MidiClip", "AudioClip") and value(c, "Disabled") != "true"
            ]
    return []


def notes(clip):
    """(beat, length, pitch) for every note heard, with loops unrolled."""
    start, end, first, last, offset = (
        float(value(clip, k, "0"))
        for k in (
            "CurrentStart",
            "CurrentEnd",
            "Loop/LoopStart",
            "Loop/LoopEnd",
            "Loop/StartRelative",
        )
    )
    source = [
        (float(n.get("Time")), float(n.get("Duration")), int(value(row, "MidiKey")))
        for row in clip.iter("KeyTrack")
        for n in row.iter("MidiNoteEvent")
        if n.get("IsEnabled") != "false"
    ]
    looped = value(clip, "Loop/LoopOn") == "true" and last - first > 1e-6
    at, position = start, first + offset
    out = []
    while at < end - 1e-6:
        stop = min(end, at + last - position) if looped else end
        for time, length, key in source:
            beat = at + time - position
            if at - 1e-6 <= beat < stop - 1e-6:
                out.append((beat, min(length, stop - beat), key))
        if not looped or stop <= at:
            break
        at, position = stop, first
    return out


def pads(track):
    """Role of each Drum Rack pad by its note, from its name or the usual layout."""
    out = {}
    for rack in track["node"].iter("DrumGroupDevice"):
        for branch in rack.findall("Branches/DrumBranch"):
            key = 128 - int(value(branch, "BranchInfo/ReceivingNote", "0"))
            name = value(branch, "Name/EffectiveName") or value(branch, "Name/UserName")
            usual = "kick" if key in KICK else "snare" if key in SNARE else ""
            out[key] = role(name) or usual
    return out


def ranges(bars):
    """{0, 1, 2, 7} as "1-3, 8". Long lists join their smallest gaps and end in ~."""
    spans = []
    for bar in sorted(bars):
        if spans and bar == spans[-1][1] + 1:
            spans[-1][1] = bar
        else:
            spans.append([bar, bar])
    joined = len(spans) > RANGES
    while len(spans) > RANGES:
        i = min(range(1, len(spans)), key=lambda k: spans[k][0] - spans[k - 1][1])
        spans[i - 1 : i + 1] = [[spans[i - 1][0], spans[i][1]]]
    text = ", ".join(f"{a + 1}-{b + 1}" if b > a else str(a + 1) for a, b in spans)
    return text + (" ~" if joined else "")


def decibels(track):
    level = float(value(track["node"], "DeviceChain/Mixer/Volume/Manual", "0"))
    return round(20 * math.log10(level), 1) if level > 0 else "-inf"


def automated(track, control):
    target = track["node"].find(f"DeviceChain/Mixer/{control}/AutomationTarget")
    ident = target.get("Id") if target is not None else None
    return ident is not None and any(
        p.get("Value") == ident
        for p in track["node"].findall(
            "AutomationEnvelopes/Envelopes/AutomationEnvelope/EnvelopeTarget/PointeeId"
        )
    )


def clip_name(clip):
    """Its name, or its file's when Live only calls it "Audio 2"."""
    name = value(clip, "Name")
    if re.fullmatch(r"(audio)?\s*\d*", name, re.I):
        path = value(clip, "SampleRef/FileRef/Path")
        name = re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0]
    return name


def sound(track, clips):
    """The instrument, or the audio used most."""
    if track["node"].tag == "AudioTrack":
        names = Counter(name for c in clips if (name := clip_name(c)))
        return names.most_common(1)[0][0][:40] if names else ""
    chain = track["node"].find("DeviceChain/DeviceChain/Devices")
    for device in chain if chain is not None else ():
        if not device.tag.startswith("Midi") and not track["folder"]:
            return label(device)
    return ""


def listen(track, measure):
    """Bars in which a track sounds, and its kick and snare hits."""
    bars, hits = set(), dict(kick=set(), snare=set())
    clips = events(track)
    kinds = pads(track)
    part = role(track["name"], sound(track, clips))
    pitches = []
    for clip in clips:
        if clip.tag == "AudioClip":
            start, end = (float(value(clip, k)) for k in ("CurrentStart", "CurrentEnd"))
            rows = [(start, end - start, None)]
        else:
            rows = notes(clip)
        for beat, length, key in rows:
            last = math.ceil((beat + length) / measure - 1e-6)
            bars.update(range(int((beat + 1e-6) // measure), last))
            if key is not None:
                pitches.append(key)
            kind = kinds.get(key) if kinds else part
            # A long audio clip is a loop, so its start says nothing about hits.
            if kind in hits and (key is not None or length <= measure + 1e-6):
                hits[kind].add(round(beat * 4) / 4)
    if not part and kinds:
        part = "drums"
    if not part and pitches and sorted(pitches)[len(pitches) // 2] < 48:
        part = "low notes"
    return dict(bars=bars, hits=hits, role=part, sound=sound(track, clips))


def pattern(heard, playing, span, measure):
    """Usual kick and snare beats in a section, and the feel they give."""
    found = {}
    for kind in ("kick", "snare"):
        seen = Counter()
        for ident in playing:
            for beat in heard[ident]["hits"][kind]:
                bar = int(beat // measure)
                if span[0] <= bar < span[1]:
                    seen[beat - bar * measure, bar] = 1
        count = Counter(at for at, _ in seen)
        found[kind] = [
            at + 1 for at in sorted(count) if count[at] * 2 >= span[1] - span[0]
        ]
    text = "; ".join(
        f"{k} " + " ".join(f"{b:g}" for b in v) for k, v in found.items() if v
    )
    if measure == 4:
        on = [b for b in found["snare"] if b == int(b)]
        feel = [
            name
            for name, yes in (
                ("four on the floor", {1, 2, 3, 4} <= set(found["kick"])),
                ("full time", on == [2, 4]),
                ("half time", on == [3]),
            )
            if yes
        ]
        if feel:
            text += f" ({', '.join(feel)})"
    return text, found["snare"]


def locators(root):
    found = root.findall("LiveSet/Locators/Locators/Locator")
    return sorted((float(value(n, "Time", "0")), value(n, "Name")) for n in found)


def split(heard, audible, total, measure):
    """Section starts, wherever enough layers or the snare change on a four-bar line."""

    def snare(n):
        return pattern(heard, audible, (n, min(n + BLOCK, total)), measure)[1]

    blocks = [
        {t for t in audible if heard[t]["bars"] & set(range(n, n + BLOCK))}
        for n in range(0, total, BLOCK)
    ]
    steps = []
    for i in range(1, len(blocks)):
        both = blocks[i - 1] | blocks[i]
        change = len(blocks[i - 1] ^ blocks[i]) / len(both) if both else 0
        old, new = snare((i - 1) * BLOCK), snare(i * BLOCK)
        if old and new and old != new:
            change = max(change, CHANGE)
        if change >= CHANGE:
            steps.append((change, i * BLOCK))
    strongest = sorted(steps, reverse=True)[: SECTIONS - 1]
    return [0, *sorted(at for _, at in strongest)]


def material(song, audible, total):
    """What each layer plays in each block of bars, to find repeats."""
    size = BLOCK * song["measure"]
    grid = [{} for _ in range(0, total, BLOCK)]
    for ident in audible:
        for start, end, what in song["tracks"][ident]["clips"]:
            last = math.ceil(end / size - 1e-6)
            for n in range(int(start // size), min(last, len(grid))):
                grid[n].setdefault(ident, set()).add(
                    (round(start - n * size, 3), round(end - start, 3), what)
                )
    return grid


def repeat(grid, first, last):
    """The earlier passage this one mostly repeats: (start bar, layers left out)."""
    if first % BLOCK:
        return None
    a, width, best = first // BLOCK, math.ceil((last - first) / BLOCK), None

    def layers(at):
        rows = grid[at : at + width]
        return {t: [r.get(t) for r in rows] for t in set().union(*rows)}

    def alike(x, y):
        """At least half of what the layer played comes back in place."""
        played = [(p, q) for p, q in zip(x, y) if p or q]
        return 2 * sum(p == q for p, q in played) >= len(played)

    now = layers(a)
    for start in range(0, a - width + 1):
        old = layers(start)
        same = sum(t in now and alike(rows, now[t]) for t, rows in old.items())
        if same >= 3 and same >= 0.4 * len(old) and (not best or same > best[0]):
            best = (same, start * BLOCK, old.keys() - now.keys())
    return best and best[1:]


def tap(device_node):
    side = next(device_node.iter("SideChain"), None)
    for target in side.iter("Target") if side is not None else ():
        text = target.get("Value", "")
        if ROUTE.match(text):
            return TAPS.get(text.rsplit("/", 1)[1], "one pad or chain")
    return ""


def links(song, order):
    """Every sidechain in words."""
    out = []
    for ident, key, device in handover.duckers(song):
        node = next(
            n
            for n in song["tracks"][ident]["node"].iter(key[-2])
            if n.get("Id") == key[-1]
        )
        by = song["tracks"][device["duck"]]
        text = (
            f"{by['name']} ({order[device['duck']]}) ducks "
            f"{song['tracks'][ident]['name']} ({order[ident]}) with {device['name']}, "
            f"{tap(node)}"
        )
        if not device["on"]:
            text += ". OFF"
        if by["muted"]:
            cut = device["cut_by_mute"]
            text += ". Trigger muted, " + ("so no ducking" if cut else "still ducks")
        out.append(text)
    return out


def build(path, tempo):
    song = handover.load(path)
    tracks, measure = song["tracks"], song["measure"]
    order = {ident: i for i, ident in enumerate(tracks)}
    heard = {ident: listen(t, measure) for ident, t in tracks.items()}
    ducked = {
        i
        for host, _, d in handover.duckers(song)
        if d["on"]
        for i in within(song, host)
    }
    audible = [i for i in tracks if not tracks[i]["folder"] and not silent(song, i)]
    total = max((max(heard[i]["bars"], default=-1) + 1 for i in audible), default=0)
    require(total, "No audible Arrangement clips in the saved Set")

    marks = [(round(t / measure), n) for t, n in locators(song["root"])]
    names = {bar: name for bar, name in marks if bar < total}
    starts = (
        sorted({0, *names}) if len(names) > 1 else split(heard, audible, total, measure)
    )
    grid = material(song, audible, total)
    sections, before = [], set()
    for start, end in zip(starts, [*starts[1:], total]):
        span = set(range(start, end))
        playing = {i for i in audible if heard[i]["bars"] & span}
        row = dict(bars=f"{start + 1}-{end}")
        if names.get(start):
            row["name"] = names[start]
        row["layers"] = len(playing)
        for key, change in (("in", playing - before), ("out", before - playing)):
            if change:
                row[key] = sorted(order[i] for i in change)
        if drums := pattern(heard, playing, (start, end), measure)[0]:
            row["drums"] = drums
        if old := repeat(grid, start, end):
            row["repeats"] = f"{old[0] + 1}-{old[0] + end - start}"
            if old[1]:
                row["without"] = sorted(order[i] for i in old[1])
        sections.append(row)
        before = playing

    rows = []
    for ident, t in tracks.items():
        state = [
            text
            for text, yes in (
                ("muted", t["muted"]),
                ("in muted group", not t["muted"] and silent(song, ident)),
                ("ducked", ident in ducked),
                ("volume automated", automated(t, "Volume")),
                ("mute automated", automated(t, "Speaker")),
            )
            if yes
        ]
        parents = line(song, ident)[1:]
        rows.append(
            [
                order[ident],
                t["name"],
                "group" if t["folder"] else heard[ident]["role"],
                order[parents[0]] if parents else None,
                decibels(t),
                ranges(heard[ident]["bars"]),
                heard[ident]["sound"],
                ", ".join(state),
            ]
        )
    result = dict(
        tempo=tempo,
        beats_per_bar=measure,
        bars=total,
        sections=sections,
        columns=[
            "index",
            "name",
            "role",
            "group",
            "fader_db",
            "bars",
            "sound",
            "state",
        ],
        tracks=rows,
    )
    if found := links(song, order):
        result["sidechain"] = found
    return result
