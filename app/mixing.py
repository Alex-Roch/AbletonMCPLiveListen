"""Which track does what in the mix of a section, and which ones cover each other.

Every sounding track, processed group and return is recorded beside Main. A
track's own output comes before its group's effects, so the group's gain is
measured per band and moment and applied to its members. A bass that its group
already ducks is therefore judged as ducked.
"""

import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import anyio
import numpy as np
import soundfile as sf

import measure
import retention
import track_ops
from listening import require

FIELDS = (
    "name is_foldable mute solo group_track has_audio_output output_routing_type "
    "input_routing_type current_monitoring_state"
)
MAIN = {"Main", "Master"}
PASS = 23  # tracks per pass beside Main
PASSES = 3
FRAME = 0.1  # seconds
QUIET = -60  # LUFS
COVER = 10  # dB by which the rest has to win for a moment to count as covered
CLOSE = 6  # dB between two tracks that compete
SHARE = 0.25  # of a band's energy, for each of them
OFTEN = 0.3  # share of the rarer one's time
COLUMNS = (
    "index name group volume pan lufs peak_db side_to_mid_db main_band "
    "covered_pct covered_by state"
).split()


def display(control):
    return control.get("$display", control["value"])


def survey(b, span):
    """Every track's state, and why the silent ones are silent."""
    rows, returns = b.read_many(
        [("live_set tracks", FIELDS), ("live_set return_tracks", "name mute solo")]
    )
    index = {t["$id"]: i for i, t in enumerate(rows)}
    names = Counter(t["name"] for t in rows + returns)
    nodes = []
    for i, t in enumerate(rows):
        parent = index.get((t.get("group_track") or {}).get("$id"))
        nodes.append(
            dict(
                index=i,
                ident=t["$id"],
                path=f"live_set tracks {i}",
                ask=i,
                name=t["name"],
                label=f"{t['name']} ({i})" if names[t["name"]] > 1 else t["name"],
                parent=parent,
                folder=t["is_foldable"] is True,
                muted=t["mute"] is True,
                solo=t["solo"] is True,
                audio=t["has_audio_output"] is True,
                out=str((t.get("output_routing_type") or {}).get("display_name", "")),
                source=str((t.get("input_routing_type") or {}).get("display_name", "")),
                live_input=t.get("current_monitoring_state") == 0,
            )
        )
    for n in nodes:
        line, at = [], n["parent"]
        while at is not None:
            line.append(at)
            at = nodes[at]["parent"]
        n["line"] = line
        # A track can leave its group and play straight into Main.
        around = nodes[n["parent"]]["name"] if line else None
        n["straight"] = bool(line) and n["out"] in MAIN and around not in MAIN
        n["elsewhere"] = bool(n["out"]) and n["out"] not in MAIN | {around, "Group"}
    soloed = [n for n in nodes if n["solo"]]
    chosen = {n["index"] for n in soloed} | {i for n in soloed for i in n["line"]}
    chosen |= {n["index"] for n in nodes if any(nodes[i]["solo"] for i in n["line"])}

    leaves = [n for n in nodes if not n["folder"]]
    clips = b.read_many(
        [
            (n["path"] + " arrangement_clips", "start_time end_time muted")
            for n in leaves
        ]
    )
    for n, found in zip(leaves, clips, strict=True):
        n["clips"] = any(
            c["muted"] is not True
            and c["end_time"] > span[0]
            and c["start_time"] < span[1]
            for c in found
        )
        if n["muted"]:
            why = "muted"
        elif any(nodes[i]["muted"] for i in n["line"]):
            why = "in a muted group"
        elif soloed and n["index"] not in chosen:
            why = "not soloed"
        elif not (n["clips"] or n["live_input"]):
            why = "no clips here"
        elif not n["audio"]:
            why = "no sound source"
        elif n["elsewhere"]:
            why = "not routed to Main or its group"
        else:
            why = None
        n["why"] = why
    sounding = {n["index"] for n in leaves if not n["why"]}
    for n in nodes:
        if n["folder"]:
            n["why"] = (
                None if any(n["index"] in nodes[i]["line"] for i in sounding) else ""
            )
    tail = [
        dict(
            index=chr(65 + i),
            ident=t["$id"],
            path=f"live_set return_tracks {i}",
            ask=f"return {i}",
            name=t["name"],
            label=t["name"],
            parent=None,
            line=[],
            folder=False,
            muted=t["mute"] is True,
            solo=t["solo"] is True,
            straight=False,
            why="muted" if t["mute"] is True else None,
        )
        for i, t in enumerate(returns)
    ]
    every = nodes + tail
    controls = b.read_many(
        [
            (f"{n['path']} mixer_device {k}", "value $display automation_state")
            for n in every
            for k in ("volume", "panning")
        ]
    )
    chains = b.read_many([(n["path"] + " devices", "is_active") for n in every])
    for n, volume, pan, chain in zip(
        every, controls[::2], controls[1::2], chains, strict=True
    ):
        n.update(
            volume=display(volume),
            pan=display(pan),
            automated=[
                k
                for k, c in (("volume", volume), ("pan", pan))
                if c.get("automation_state")
            ],
            devices=len(chain),
            on=sum(d["is_active"] is True for d in chain),
        )
    return every, [n["label"] for n in every if n["solo"]]


def changes_sound(group):
    """A group without effects at 0 dB passes its tracks through untouched."""
    return bool(
        group["devices"]
        or group["automated"]
        or not str(group["volume"]).startswith(("0.0", "-0.0"))
        or group["pan"] not in ("C", 0, 0.0)
    )


def requests(b, wanted, everything):
    """What each pass records, by stand-in name, with the input to choose."""
    order = b.read_many(
        [
            ("live_set tracks", "name has_audio_output"),
            ("live_set return_tracks", "name"),
        ]
    )
    listed = [t for t in order[0] if t["has_audio_output"] is True] + order[1]
    same = {}
    for t in listed:
        same.setdefault(t["name"], []).append(t["$id"])
    parts = {
        f"part{k}": dict(
            path=n["path"],
            ask=n["ask"],
            name=n["name"],
            nth=same[n["name"]].index(n["ident"]),
            of=len(same[n["name"]]),
        )
        for k, n in enumerate(everything)
        if n in wanted
    }
    keys = list(parts)
    return [
        {k: parts[k] for k in keys[i : i + PASS]} for i in range(0, len(keys), PASS)
    ]


def spectrum(x, rate):
    """Energy per moment and band, both channels, so wide sounds count fully."""
    from MCP_Server.mix_analysis import band_energies

    return sum(
        band_energies(x[:, [ch]], rate, frame_seconds=FRAME) for ch in range(x.shape[1])
    )


def ear(rate):
    """The loudness weighting of each band, as LUFS uses it."""
    from MCP_Server.audio_analysis import _k_weight
    from MCP_Server.mix_analysis import MASKING_BANDS

    impulse = np.zeros((rate, 1))
    impulse[0] = 1
    response = np.abs(np.fft.rfft(_k_weight(impulse, rate)[:, 0])) ** 2
    return np.array([response[round(math.sqrt(a * z))] for _, a, z in MASKING_BANDS])


def read(path, take):
    """The section of one part, cut exactly like Main's."""
    info = sf.info(path)
    report = take["report"]
    a, z = report["requested_frames"]
    require(
        info.samplerate == report["rate"] and info.frames >= z, "Short or odd recording"
    )
    x, _ = sf.read(path, start=a, frames=z - a, always_2d=True)
    require(len(x) == z - a and np.isfinite(x).all(), "Incomplete recording")
    return x if x.shape[1] == 2 else np.repeat(x[:, :1], 2, axis=1)


def describe(x, rate):
    from MCP_Server.audio_analysis import integrated_loudness
    from MCP_Server.mix_analysis import _side_to_mid

    peak = float(np.abs(x).max())
    width = _side_to_mid(x)
    return dict(
        lufs=integrated_loudness(x, rate)[0],
        peak_db=round(20 * math.log10(peak), 1) if peak > 0 else None,
        side_to_mid_db=None if width is None else max(width, -60.0),
    )


def listen(every, files, take):
    """Measure each part, then carry the groups' gain down to their members."""
    rate = take["report"]["rate"]
    weight = ear(rate)
    bus, gain = {}, {}

    def facts_of(x):
        return dict(describe(x, rate), energy=spectrum(x, rate))

    known = [n for n in every if id(n) in files]
    with ThreadPoolExecutor(4) as pool:
        found = pool.map(lambda n: facts_of(read(files[id(n)], take)), known)
        facts = {n["index"]: f for n, f in zip(known, found, strict=True)}
    # Members follow their group, so going backwards completes a group first.
    for n in reversed(every):
        if n["why"] is not None:
            continue
        key = n["index"]
        inside = bus.pop(key, None)
        if key not in facts:
            if inside is None:
                continue
            facts[key] = facts_of(inside)
        elif n["folder"] and inside is not None:
            before = spectrum(inside, rate)
            gain[key] = np.clip(
                facts[key]["energy"] / np.maximum(before, 1e-12), 0, 100
            )
        if n["parent"] is not None and not n["straight"]:
            x = read(files[id(n)], take) if id(n) in files else inside
            bus[n["parent"]] = bus.get(n["parent"], 0) + x
    for n in every:
        f = facts.get(n["index"])
        if f is None:
            continue
        raw = f["energy"]
        at = n
        while at["parent"] is not None and not at["straight"]:
            at = every[at["parent"]]
            if at["index"] in gain:
                f["energy"] = f["energy"] * gain[at["index"]]
        old, new = float((raw * weight).sum()), float((f["energy"] * weight).sum())
        if old > 0 and new > 0 and f["lufs"] > QUIET:
            f["lufs"] = round(f["lufs"] + 10 * math.log10(new / old), 1)
    return facts, weight


def bands():
    from MCP_Server.mix_analysis import MASKING_BANDS

    return [
        f"{name} {a:g}-{z:g}" if z <= 1000 else f"{name} {a / 1000:g}-{z / 1000:g}k"
        for name, a, z in MASKING_BANDS
    ]


def judge(parts, facts, weight):
    """Who leads each band, who is covered by whom, and which pairs compete."""
    names = [n["label"] for n in parts]
    stack = np.stack([facts[n["index"]]["energy"] for n in parts])
    total = stack.sum(axis=0)
    share = stack / np.maximum(total, 1e-20)
    # A band matters while it is within 30 dB of the loudest one.
    matters = total >= total.max(axis=1, keepdims=True) * 1e-3
    matters &= total > 1e-9
    titles = bands()
    whole = stack.sum(axis=1)
    leaders = {}
    for k, title in enumerate(titles):
        sum_ = whole[:, k].sum()
        if sum_ <= 0:
            continue
        best = np.argsort(-whole[:, k])[:3]
        leaders[title] = ", ".join(
            f"{names[i]} {100 * whole[i, k] / sum_:.0f}%"
            for i in best
            if whole[i, k] >= 0.1 * sum_
        )

    limit = 1 / (1 + 10 ** (COVER / 10))
    covered = []
    for i in range(len(parts)):
        value = stack[i] * weight
        under = (share[i] < limit) & (stack[i] > 0)
        lost = float((value * under).sum())
        by = ""
        if lost > 0:
            others = (share * under * value).sum(axis=(1, 2))
            others[i] = 0
            by = names[int(np.argmax(others))]
        covered.append((round(100 * lost / max(float(value.sum()), 1e-20)), by))

    # Present means within 20 dB of the track's own loudest moment in the band.
    present = (stack >= stack.max(axis=1, keepdims=True) * 0.01) & (share >= 0.05)
    present &= matters
    pairs = []
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            near = np.abs(10 * np.log10((stack[i] + 1e-20) / (stack[j] + 1e-20)))
            both = (share[i] >= SHARE) & (share[j] >= SHARE) & (near <= CLOSE) & matters
            rarer = np.minimum(present[i].sum(axis=0), present[j].sum(axis=0))
            found = {}
            for k, title in enumerate(titles):
                moments = int(both[:, k].sum())
                if moments * FRAME >= 0.5 and moments >= OFTEN * rarer[k]:
                    found[title] = min(100, round(100 * moments / max(rarer[k], 1)))
            if found:
                size = max(found.values()) + 10 * len(found)
                pairs.append((size, [names[i], names[j], found]))
    pairs.sort(key=lambda p: -p[0])
    return leaders, covered, [p for _, p in pairs[:8]]


def state(n):
    words = []
    if n["folder"]:
        words.append("group")
    if n["solo"]:
        words.append("solo")
    if n["straight"]:
        words.append("bypasses its group")
    if n.get("live_input") and n.get("source"):
        words.append(f"live input from {n['source']}")
    if n["devices"] and not n["on"]:
        words.append("all devices off")
    words += [f"{k} automated" for k in n["automated"]]
    return ", ".join(words)


def table(every, facts, covered):
    titles = bands()
    rows = []
    for n in every:
        f = facts.get(n["index"])
        if f is None or f["lufs"] <= QUIET:
            continue
        pct, by = covered.get(n["index"], (None, ""))
        rows.append(
            [
                n["index"],
                n["name"],
                n["parent"],
                n["volume"],
                n["pan"],
                round(f["lufs"], 1),
                f["peak_db"],
                f["side_to_mid_db"],
                titles[int(np.argmax(f["energy"].sum(axis=0)))].rsplit(" ", 1)[0],
                pct,
                by if pct and pct >= 25 else "",
                state(n),
            ]
        )
    return rows


async def section(b, bar, bars):
    """Record and measure one section. Leaves only the take of Main on disk."""
    song = b.song()
    beat = 4 * song["signature_numerator"] / song["signature_denominator"]
    span = ((bar - 1) * beat, (bar - 1 + bars) * beat)
    every, solos = await anyio.to_thread.run_sync(survey, b, span)
    parts = [n for n in every if n["why"] is None and not n["folder"]]
    require(any(type(n["index"]) is int for n in parts), "No track plays in these bars")
    wanted = parts + [
        n for n in every if n["folder"] and n["why"] is None and changes_sound(n)
    ]
    passes = requests(b, wanted, every)
    require(
        len(passes) <= PASSES,
        f"{len(wanted)} tracks play here. The most is {PASS * PASSES}",
    )
    files, takes, loose = {}, [], []
    try:
        for chosen in passes:
            take, found, previous = await b.capture_parts(bar, bars, chosen)
            takes.append(take)
            loose.append((list(found.values()), previous))
            files.update({id(every[int(k[4:])]): p for k, p in found.items()})
        require(len({t["report"]["rate"] for t in takes}) == 1, "Sample rate changed")
        facts, weight = await anyio.to_thread.run_sync(listen, every, files, takes[0])
        heard = [
            n
            for n in parts
            if n["index"] in facts and facts[n["index"]]["lufs"] > QUIET
        ]
        require(heard, "The recorded tracks are silent here")
        leaders, covered, pairs = await anyio.to_thread.run_sync(
            judge, heard, facts, weight
        )
    finally:
        with anyio.CancelScope(shield=True):
            for paths, previous in loose:
                retention.release(b, paths, previous)
            retention.discard(b, takes[1:])
    covered = {n["index"]: c for n, c in zip(heard, covered, strict=True)}
    return dict(
        every=every,
        solos=solos,
        parts=parts,
        facts=facts,
        covered=covered,
        leaders=leaders,
        pairs=pairs,
        take=takes[0],
    )


def main_numbers(take):
    from pathlib import Path

    return measure.describe(Path(take["directory"]) / "range.wav")


def report(found, bar, bars):
    every, facts = found["every"], found["facts"]
    away = {}
    for n in every:
        if n["why"]:
            away.setdefault(n["why"], []).append(n["label"])
    silent = [
        n["label"]
        for n in found["parts"]
        if facts.get(n["index"], dict(lufs=-99))["lufs"] <= QUIET
        and type(n["index"]) is int
    ]
    if silent:
        away["silent here"] = silent
    out = dict(
        bars=f"{bar}-{bar + bars - 1}",
        take=retention.take_id(found["take"]),
        main=main_numbers(found["take"]),
        columns=COLUMNS,
        tracks=table(every, facts, found["covered"]),
        bands=found["leaders"],
        compete=found["pairs"],
        not_heard=away,
    )
    if found["solos"]:
        out["warning"] = "Solo is on, so this is not the full mix: " + ", ".join(
            found["solos"]
        )
    return out


def against(one, two, bar, bars):
    """How each track's level moved from one section to the other."""
    a, z = one["facts"], two["facts"]
    main = [main_numbers(f["take"])["integrated_lufs"] for f in (one, two)]
    out = dict(
        bars=f"{bar}-{bar + bars - 1}",
        main_lufs=main[1],
        main_change=round(main[1] - main[0], 1),
    )

    def plays(facts, n):
        return n["index"] in facts and facts[n["index"]]["lufs"] > QUIET

    rows, only, new = [], [], []
    for n in one["every"]:
        first, second = plays(a, n), plays(z, n)
        if first and second:
            by = z[n["index"]]["lufs"] - a[n["index"]]["lufs"]
            if abs(by - out["main_change"]) >= 1:
                rows.append(
                    [n["label"], round(by, 1), round(by - out["main_change"], 1)]
                )
        elif not n["folder"] and first != second:
            (only if first else new).append(n["label"])
    rows.sort(key=lambda r: -abs(r[1]))
    out.update(
        columns=["track", "level_change", "against_mix"],
        moved=rows,
        only_in_first=only,
        only_in_second=new,
    )
    return out


async def run(b, bar, bars, compare_bar):
    held = [t for rows in track_ops.solo_state(b) for t in rows if t["solo"]]
    require(
        compare_bar is None or not held, "Clear solos before comparing two sections"
    )
    second = await section(b, compare_bar, bars) if compare_bar else None
    found = await section(b, bar, bars)
    result = await anyio.to_thread.run_sync(report, found, bar, bars)
    if second:
        result["compared"] = await anyio.to_thread.run_sync(
            against, found, second, compare_bar, bars
        )
        retention.discard(b, [second["take"]])
    result["cleanup"] = retention.rotate(b, context=found["take"])
    return result
