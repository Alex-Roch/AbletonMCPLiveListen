"""What a finished copy still leaves open, compared with the original it came from.

The comparison reads two saved files. It never writes and needs no playback.
"""

import re
import shutil

import edits
import envelopes
import live_files
import track_ops
from listening import CheckFailed, digest, require

OLD = "(old) "
GREY = 55
BLOCK = 8  # bars compared when looking for repeated sections
KINDS = ("MidiTrack", "AudioTrack", "GroupTrack")
STOCK = dict(
    StereoGain="Utility",
    Eq8="EQ Eight",
    Compressor2="Compressor",
    OriginalSimpler="Simpler",
    DrumGroupDevice="Drum Rack",
    InstrumentGroupDevice="Instrument Rack",
    AudioEffectGroupDevice="Audio Effect Rack",
    MultibandDynamics="Multiband Dynamics",
)
ROLES = re.compile(
    "kick|snare|clap|hat|cymbal|crash|ride|tom|rim|stick|perc|shaker|tamb|conga|drum|"
    "break|beat|kit|sub|bass|reese|808|lead|melody|hook|pluck|arp|pad|chord|piano|keys|"
    "rhodes|organ|bell|mallet|string|violin|viola|cello|pizz|brass|horn|flute|sax|"
    "guitar|synth|stab|voc|vox|voice|choir|chop|sample|loop|fx|riser|impact|sweep|"
    "noise|foley|texture|atmos|ambien|drone|bus",
    re.I,
)
ROUTE = re.compile(r"(?:Audio|Midi)(?:In|Out)/Track\.(\d+)/")
# Measured in Live 12.4: a muted track still feeds a sidechain before its mixer.
# Only the Post Mixer tap goes quiet, and a muted group stops neither.
POST_MIXER = "/TrackOut"


def value(node, path, default=""):
    hit = node.find(path)
    return hit.get("Value", default) if hit is not None else default


def label(device):
    for path in (
        "UserName",
        "PluginDesc/Vst3PluginInfo/Name",
        "PluginDesc/VstPluginInfo/PlugName",
    ):
        if value(device, path):
            return value(device, path)
    return STOCK.get(device.tag, device.tag)


def devices(chain, where=()):
    """Every device with a key that survives edits elsewhere, racks included."""
    for node in chain if chain is not None else ():
        key = (*where, node.tag, node.get("Id"))
        trigger = tap = None
        if node.tag not in envelopes.RACKS:
            side = next(node.iter("SideChain"), None)
            if side is not None and value(side, "OnOff/Manual") == "true":
                for target in side.iter("Target"):
                    if route := ROUTE.match(target.get("Value", "")):
                        trigger, tap = route[1], target.get("Value")
                        break
        yield (
            key,
            dict(
                name=label(node),
                on=value(node, "On/Manual") == "true",
                duck=trigger,
                cut_by_mute=bool(tap and tap.endswith(POST_MIXER)),
            ),
        )
        for branch in node.findall("Branches/*"):
            inner = next(branch.iter("Devices"), None)
            yield from devices(inner, (*key, branch.get("Id")))


def content(clip):
    """Identify what a clip plays, wherever it sits."""
    loop = [value(clip, "Loop/" + k) for k in ("LoopStart", "StartRelative")]
    if clip.tag == "AudioClip":
        return (
            value(clip, "SampleRef/FileRef/Path"),
            *loop,
            value(clip, "PitchCoarse"),
        )
    notes = [
        (value(row, "MidiKey"), n.get("Time"), n.get("Duration"), n.get("Velocity"))
        for row in clip.iter("KeyTrack")
        for n in row.iter("MidiNoteEvent")
    ]
    return (digest(sorted(notes)), *loop)


def load(path):
    """Tracks of a saved Set, keyed by the ID Live keeps between saves."""
    _, root = envelopes.read(path)
    main = root.find("LiveSet/MainTrack")
    meter = value(
        main if main is not None else root,
        "DeviceChain/Mixer/TimeSignature/Manual",
        "201",
    )
    # Live stores the meter as one number: 99 per denominator step, then numerator.
    beats = (int(meter) % 99 + 1) * 4 / 2 ** (int(meter) // 99)
    tracks = {}
    for node in root.find("LiveSet/Tracks"):
        if node.tag not in KINDS:
            continue
        lane = node.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation")
        if lane is None:
            lane = node.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation")
        clips = lane.find("Events") if lane is not None else None
        tracks[node.get("Id")] = dict(
            node=node,
            name=value(node, "Name/EffectiveName"),
            group=value(node, "TrackGroupId", "-1"),
            folder=node.tag == "GroupTrack",
            muted=value(node, "DeviceChain/Mixer/Speaker/Manual") != "true",
            devices=dict(devices(node.find("DeviceChain/DeviceChain/Devices"))),
            clips=[
                (
                    float(value(c, "CurrentStart")),
                    float(value(c, "CurrentEnd")),
                    content(c),
                )
                for c in (clips if clips is not None else ())
                if c.tag in ("MidiClip", "AudioClip") and value(c, "Disabled") != "true"
            ],
            routes={
                m[1]
                for t in node.iter("Target")
                if (m := ROUTE.match(t.get("Value", "")))
            },
        )
    others = [
        node
        for node in root.find("LiveSet")
        if node.tag in ("MainTrack", "MasterTrack", "PreHearTrack")
    ] + [n for n in root.find("LiveSet/Tracks") if n.tag == "ReturnTrack"]
    return dict(
        root=root,
        tracks=tracks,
        measure=beats,
        shared={
            m[1]
            for node in others
            for t in node.iter("Target")
            if (m := ROUTE.match(t.get("Value", "")))
        },
    )


def line(song, ident):
    """A track and the groups around it, inside out."""
    seen = []
    while ident in song["tracks"] and ident not in seen:
        seen.append(ident)
        ident = song["tracks"][ident]["group"]
    return seen


def silent(song, ident):
    return any(song["tracks"][i]["muted"] for i in line(song, ident))


def within(song, ident):
    return [i for i in song["tracks"] if ident in line(song, i)]


def duckers(song):
    """Devices keyed from another track: (track, device key, device)."""
    return [
        (ident, key, device)
        for ident, t in song["tracks"].items()
        for key, device in t["devices"].items()
        if device["duck"] in song["tracks"]
    ]


def triggers(path):
    """Name of each trigger track, with the tracks it ducks."""
    song = load(path)
    found = {}
    for ident, _, device in duckers(song):
        name = song["tracks"][device["duck"]]["name"]
        found.setdefault(name.casefold(), []).append(song["tracks"][ident]["name"])
    return found


def blocks(song):
    """What each audible track plays in each block of bars."""
    size = BLOCK * song["measure"]
    out = {}
    for ident, t in song["tracks"].items():
        if t["folder"] or silent(song, ident):
            continue
        for start, end, what in t["clips"]:
            for n in range(int(start // size), int((end - 1e-6) // size) + 1):
                row = out.setdefault(n, {}).setdefault(ident, set())
                row.add((round(start - n * size, 3), round(end - start, 3), what))
    return out


def dropped(song):
    """Layers of a section that are absent where most of it returns."""
    grid = blocks(song)
    found = set()
    best = None
    for later in sorted(grid):
        # On a tie, carry on through the passage the previous block came from.
        follow = best[1] + 1 if best else None
        best = None
        for first in sorted(n for n in grid if n < later):
            a, b = grid[first], grid[later]
            same = sum(a[t] == b.get(t) for t in a)
            if same < 3 or same < 0.4 * len(a):
                continue
            if not best or (same, first == follow) > (best[0], best[1] == follow):
                best = (same, first)
        if best:
            for t in grid[best[1]].keys() - grid[later].keys():
                found.add((best[1], later, t))
    return found


def missing(source, copy):
    """Dropped layers the original did not already drop, as readable rows."""
    known = dropped(source)
    rows = {}
    for first, later, track in dropped(copy):
        if (first, later, track) not in known:
            rows.setdefault((first, later), []).append(track)
    merged = []
    for (first, later), tracks in sorted(rows.items(), key=lambda r: r[0][1]):
        tracks = sorted(tracks, key=list(copy["tracks"]).index)
        last = merged[-1] if merged else None
        if last and last[1] == later and last[0] == first and last[4] == tracks:
            last[0], last[1] = first + 1, later + 1
        else:
            merged.append([first + 1, later + 1, first, later, tracks])
    return [
        f"Bars {later * BLOCK + 1}-{after * BLOCK} repeat bars "
        f"{first * BLOCK + 1}-{until * BLOCK} without: "
        + ", ".join(copy["tracks"][t]["name"] for t in tracks)
        for until, after, first, later, tracks in merged[:6]
    ]


def ducking(source, copy):
    tracks, out = copy["tracks"], []
    links = duckers(copy)
    for ident, key, device in links:
        was = source["tracks"].get(ident, {}).get("devices", {}).get(key)
        key_track = tracks[device["duck"]]
        name = f"{device['name']} on '{tracks[ident]['name']}'"
        if was is None or was["on"]:
            if not device["on"]:
                out.append(f"{name} is off, so nothing ducks there")
            old = source["tracks"].get(device["duck"])
            if silent(copy, device["duck"]) and not (
                old and silent(source, device["duck"])
            ):
                if key_track["muted"] and device["cut_by_mute"]:
                    note = "is muted, which stops the ducking"
                else:
                    note = (
                        "is silent but still ducks it. Check that this follows the new "
                        "kick"
                    )
                out.append(f"'{key_track['name']}' triggers {name} and {note}")
            ends = max((c[1] for c in key_track["clips"]), default=0)
            music = max(
                (c[1] for i in within(copy, ident) for c in tracks[i]["clips"]),
                default=0,
            )
            before = max((c[1] for c in old["clips"]), default=0) if old else ends
            if music - ends > BLOCK * copy["measure"] and ends <= before:
                out.append(
                    f"'{key_track['name']}' triggers {name} and has no clips after "
                    f"bar {ends / copy['measure']:g}"
                )
    if links:
        ducked = {ident for ident, _, _ in links}
        outside = [
            t["name"]
            for ident, t in tracks.items()
            if ident not in source["tracks"]
            and t["clips"]
            and not silent(copy, ident)
            and not ducked & set(line(copy, ident))
            and ident not in {device["duck"] for _, _, device in links}
        ]
        if outside:
            places = dict.fromkeys(tracks[ident]["name"] for ident, _, _ in links)
            out.append(
                f"New tracks outside '{', '.join(places)}' are not ducked: "
                + ", ".join(outside)
            )
    return out


def switched(source, copy):
    out = []
    for ident, t in copy["tracks"].items():
        old = source["tracks"].get(ident)
        if old is None or silent(copy, ident):
            continue
        for key, device in old["devices"].items():
            now = t["devices"].get(key)
            if device["on"] and not device["duck"] and not (now and now["on"]):
                state = "off" if now else "gone"
                out.append(f"{device['name']} on '{t['name']}' is {state}")
    return out


def leftovers(source, copy):
    """Outermost tracks that played in the original and are silent now."""
    out, retired = [], []
    keys = {device["duck"] for _, _, device in duckers(copy)}
    for ident, t in copy["tracks"].items():
        # The ducking section already covers a silent trigger.
        if ident in keys or not t["muted"] or silent(copy, t["group"]):
            continue
        inside = within(copy, ident)
        if t["name"].startswith(OLD):
            retired.append(t["name"])
        elif ident not in source["tracks"]:
            out.append(f"{t['name']} (new)")
        elif not silent(source, ident) and any(
            copy["tracks"][i]["clips"] for i in inside
        ):
            more = f" (group of {len(inside) - 1})" if len(inside) > 1 else ""
            out.append(t["name"] + more)
    return out, retired


def unclear(source, copy):
    return [
        t["name"] + (f" ({', '.join(d['name'] for d in first)})" if first else "")
        for ident, t in copy["tracks"].items()
        for first in [list(t["devices"].values())[:1]]
        if source["tracks"].get(ident, {}).get("name") != t["name"]
        and not t["name"].startswith(OLD)
        and not ROLES.search(t["name"])
    ]


def compare(source, copy):
    """Open points only. Each may be deliberate, so nothing here blocks."""
    muted, retired = leftovers(source, copy)
    found = dict(
        ducking=ducking(source, copy),
        switched_off=switched(source, copy),
        muted_leftovers=muted,
        retired=retired,
        missing_in_repeats=missing(source, copy),
        unclear_names=unclear(source, copy),
    )
    return {k: v for k, v in found.items() if v}


def check_retire(b, index):
    """A replaced track may go quiet only if nothing is keyed from it."""
    keyed = triggers(b.expected)
    for row in track_ops.layout(b, index, validate=False):
        places = keyed.get(row["name"].casefold())
        require(
            not places,
            f"'{row['name']}' triggers the ducking on {', '.join(places or [])}. "
            "Play the new kick there, or mute it with set and keep it as a silent trigger",
        )


def retired(b, source):
    """Outermost tracks AMLL retired, with the tracks inside them."""
    original = {t["name"] for t in source["tracks"].values()}
    rows = b.get("live_set tracks", "name mute")
    out, taken = [], set()
    for i, row in enumerate(rows):
        if (
            row["name"].startswith(OLD)
            and row["mute"] is True
            and row["name"] not in original
            and i not in taken
        ):
            members = track_ops.layout(b, i)
            taken |= set(range(i, i + len(members)))
            out.append((i, members))
    return out


async def remove(b, source_path, checksum):
    """Delete retired tracks from the open copy. A complete file is kept beside it."""
    from composition import AUTO_NAME, ROUTES

    source = load(source_path)
    groups = retired(b, source)
    require(groups, "Nothing is retired. Use the retire operation first")
    saved = await live_files.checkpoint(b, checksum(b.expected))
    song = load(b.expected)
    rows = b.get("live_set tracks", "name")
    order = list(song["tracks"])
    require(
        [song["tracks"][i]["name"] for i in order] == [r["name"] for r in rows],
        "The saved file and the open Set list different tracks",
    )
    gone = {order[i + n] for i, members in groups for n in range(len(members))}
    require(len(gone) < len(order), "A Set needs at least one track")
    used = set(song["shared"]).union(
        *(t["routes"] for i, t in song["tracks"].items() if i not in gone)
    )
    require(
        not used & gone,
        "Other tracks still take a signal from: "
        + ", ".join(song["tracks"][i]["name"] for i in order if i in used & gone),
    )

    full = b.expected.with_name(b.expected.stem + " complete.als")
    n = 2
    while full.exists():
        full = b.expected.with_name(f"{b.expected.stem} complete {n}.als")
        n += 1
    with b.expected.open("rb") as old, full.open("xb") as new:
        shutil.copyfileobj(old, new)
    require(
        checksum(full) == saved == checksum(b.expected),
        f"The complete version {full.name} could not be verified. Nothing was removed",
    )

    view = b.state()["view"]
    before = b.scan(expected_view=view)
    ids = [m["$id"] for _, members in groups for m in members]
    b.mix_cache = b.candidate = b.composed_view = None
    try:
        for index, members in reversed(groups):
            now = track_ops.ids(b)
            mine = [m["$id"] for m in members]
            require(now[index : index + len(mine)] == mine, "Track order changed")
            edits.call(b, "live_set", "delete_track", index)
            require(
                track_ops.ids(b) == now[:index] + now[index + len(mine) :],
                "Live removed something else",
            )
        after = b.scan(expected_view=view)
        before["tracks"] = [t for t in before["tracks"] if t["$id"] not in ids]
        for state in (before, after):
            for t in state["tracks"] + state["returns"]:
                for k in ROUTES:
                    t.pop(k, None)
                t["name"] = AUTO_NAME.sub("", t["name"])
        require(
            all(before[k] == after[k] for k in ("song", "tracks", "returns", "main")),
            "Something else changed while removing tracks",
        )
        await live_files.checkpoint(b, saved)
    except Exception as e:
        raise CheckFailed(
            f"Stopped while removing tracks: {e}. The complete version is {full}"
        ) from e
    return dict(
        removed=[m["name"] for _, members in groups for m in members],
        complete_version=str(full),
        path=str(b.expected),
        note="Earlier tickets can no longer be rolled back in this copy.",
    )
