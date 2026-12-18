"""Audible calibration and blinded, reversible edits for the disposable study only."""

from pathlib import Path
import secrets
import time
import soundfile as sf
from bridge import check_copy, extended_tools
from listening import require, save, compare
from blind import seal
import anyio


def fixture(b):
    check_copy(b.song(), b.expected)
    ts = b.get("live_set tracks", "name")
    names = ["Study " + n for n in ("Pulse", "Rim", "Air", "Low", "Glass")]
    require(
        [t["name"] for t in ts[-5:]] == names and b.song()["tempo"] == 120,
        "The disposable fixture is not present",
    )
    return len(ts) - 5


async def cut(b):
    fixture(b)
    parent = "live_set master_track devices"
    devices = b.get(parent, "name class_name")
    require(
        len(devices) == 1 and devices[0]["name"] == "Utility",
        "Only a fresh Main Utility expected",
    )
    p = parent + ' 0 parameters "Output"'
    old = b.get(p, "name value $display automation_state")
    require(
        old["automation_state"] == 0 and old["value"] == 0, "Expected unautomated 0 dB"
    )
    save(
        b.folder / ("gain-" + str(time.time_ns()) + ".json"),
        dict(set=str(b.expected), original=old),
    )
    ops, _, _ = extended_tools.prepared_settings(parent + " 0", {"Output": "-12 dB"})
    try:
        b.send_command("batch", dict(commands=ops))
        now = b.get(p, "name value $display")
        require(now["$id"] == old["$id"] and now["value"] < 0, str(now))
        result = await b.capture(1, 2, 0)
        return dict(readback=now, capture=result)
    finally:
        with anyio.CancelScope(shield=True):
            latest = b.get(p, "name value $display")
            if latest["$id"] == old["$id"] and ("now" not in locals() or latest == now):
                b.send_command(
                    "lom_set", dict(path=p, property="value", value=old["value"])
                )
            require(
                b.get(p, "name value $display automation_state") == old,
                "Check Utility restoration",
            )


async def trial(b, folder, trial_number):
    require(not folder.exists(), "Use a new trial folder")
    first = fixture(b)
    # Select the event and order privately. Rounds use different instrument families.
    lane = ["Rim", "Pulse"][trial_number - 1]
    index = first + int(lane == "Rim")
    candidates = [
        n
        for n in b.notes(index, 0)["notes"]
        if 8.5 <= n["start_time"] < 16 and n["start_time"] % 1 == 0 and not n["mute"]
    ]
    note = secrets.choice(candidates)
    base = await b.capture(3, 2, 1)
    ticket = b.change(index, 0, note["note_id"], True)
    try:
        edit = await b.capture(3, 2, 1)
    finally:
        with anyio.CancelScope(shield=True):
            b.revert(ticket)
    dirs = [Path(r["directory"]) for r in (base, edit)]
    comparison = compare(*dirs)
    waves = [sf.read(p / "range.wav")[0] for p in dirs]
    seal(
        folder,
        *waves,
        dict(
            lane=lane,
            seconds=(note["start_time"] - 8) / 2,
            beat_in_excerpt=note["start_time"] - 8,
            ticket=ticket,
            comparison=comparison,
            captures=[str(d) for d in dirs],
        ),
        base["report"]["rate"],
    )
