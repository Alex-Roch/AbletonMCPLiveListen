"""Object readback, cancellation and envelope guards. Audio is evaluated separately in Live."""

import asyncio
import json
import pytest
import companion  # noqa: F401
from demo import simulated
import automation
import edits
import note_edits
from listening import Range


def note(i, p, t):
    return dict(
        note_id=i, pitch=p, start_time=t, duration=0.5, velocity=80, probability=1.0
    )


def fixture():
    return dict(
        track={"$id": 1},
        clip={
            "$id": 2,
            "muted": False,
            "start_time": 4,
            "end_time": 8,
            "start_marker": 0,
            "looping": True,
            "loop_start": 0,
            "loop_end": 4,
        },
        notes=[note(2, 60, 0), note(3, 62, 1)],
    )


@pytest.mark.parametrize(
    "patch",
    [
        [{"note_id": 3, "pitch": 60, "start_time": 0.25}],
        [{"note_id": 3, "pitch": 66}, {"note_id": 3, "velocity": 77}],
        [{"note_id": 0, "pitch": 64}],
        [{"note_id": 3, "duration": 4}],
        [{"note_id": 3, "velocity": 0}],
        [{"note_id": 2, "start_time": float("nan")}],
        [{"note_id": 2, "probability": 1.1}],
        [{"note_id": 2, "pitch": 60}],
        [{"note_id": 2, "mute": True}],
    ],
)
def test_rejected_patch(patch):
    original = fixture()
    with pytest.raises(RuntimeError):
        note_edits.plan(original, patch, Range(2, 1, 120))
    assert original == fixture()


def test_bounds_and_loop():
    original = fixture()
    patches = [dict(note_id=2, velocity=88)]
    with pytest.raises(RuntimeError):
        note_edits.plan(original, patches, Range(1, 1, 120))
    original["clip"]["loop_end"] = 2
    with pytest.raises(RuntimeError):
        note_edits.plan(original, patches, Range(2, 1, 120))


def test_existing_clip_transaction(tmp_path, monkeypatch):
    with simulated(tmp_path / "sim") as (b, sim):

        async def capture(*args, **kwargs):
            return dict(directory=str(tmp_path))

        monkeypatch.setattr(b, "capture", capture)
        monkeypatch.setattr(edits, "compare", lambda *a, **k: {})
        spec = dict(
            kind="instrument",
            instrument="Operator",
            name="Source",
            notes=[
                dict(pitch=60, start_time=0.5, duration=0.5, velocity=80),
                dict(pitch=64, start_time=2, duration=0.5, velocity=75),
            ],
        )
        asyncio.run(edits.audition_edit(b, spec, 1, 1, "fixture"))
        i = spec["track"]
        original = b.notes(i, 0)
        patch = dict(
            note_id=original["notes"][0]["note_id"],
            start_time=0.25,
            duration=0.75,
            pitch=62,
            velocity=90,
            probability=0.75,
        )
        change = dict(kind="notes", track=i, clip=0, changes=[patch])
        result = asyncio.run(edits.audition_edit(b, change, 1, 1, "lift"))
        tx = json.loads((b.folder / (result["ticket"] + ".json")).read_text())
        assert b.notes(i, 0)["notes"][1] == original["notes"][1]
        assert b.notes(i, 0)["notes"][0]["pitch"] == 62
        sim.song.tracks[0].mute = True
        with pytest.raises(RuntimeError):
            edits.restore(b, tx)
        sim.song.tracks[0].mute = False
        edits.restore(b, tx)
        assert b.notes(i, 0) == original

        async def cancelled(*args, **kwargs):
            if kwargs:
                raise asyncio.CancelledError()
            return await capture()

        monkeypatch.setattr(b, "capture", cancelled)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(edits.audition_edit(b, change, 1, 1, "cancel"))
        assert b.notes(i, 0) == original


def lane():
    return dict(
        name="Output",
        points=[dict(time=0, value=0), dict(time=2, value=-0.5), dict(time=4, value=0)],
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("time", 0),
        ("time", 0.01),
        ("time", 5),
        ("value", 0.3),
        ("value", -1.1),
        ("value", float("nan")),
    ],
)
def test_automation_bounds(field, value):
    s = lane()
    s["points"][1][field] = value
    with pytest.raises(RuntimeError):
        automation.validate(s, Range(2, 1, 120))


def test_playback_verification():
    s = lane()
    automation.validate(s, Range(2, 1, 120))
    tx = dict(spec=s, playback=[[4, 0], [5, -0.25], [6, -0.5], [7, -0.25], [8, 0]])
    automation.verify_playback(tx)
    for values in (
        [],
        [[4, 0], [5, 0], [6, 0], [7, 0]],
        [[4, 0], [5, 0.25], [6, 0.5], [7, 0.25]],
    ):
        with pytest.raises(RuntimeError):
            automation.verify_playback(dict(tx, playback=values))


def test_automation_transport_gate(tmp_path):
    with simulated(tmp_path / "sim") as (b, sim):
        s = b.song()
        gate = automation.Pass(b, dict(song=s["$id"], lane={"$id": 123}))
        with pytest.raises(RuntimeError):
            gate.send("lom_call", dict(path="live_set", method="stop_playing"), s, {})
        with pytest.raises(RuntimeError):
            gate.send(
                "lom_set",
                dict(path="live_set", property="record_mode", value=False),
                dict(s, record_mode=True),
                {},
            )
        sim.song.tracks[0].arm = True
        with pytest.raises(RuntimeError):
            automation.unarmed(b)
        assert sim.song.tracks[0].arm


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_failed_automation_removes_only_new_utility(tmp_path, monkeypatch, error):
    with simulated(tmp_path / "sim") as (b, sim):
        before = b.fingerprint()

        async def capture(*args, **kwargs):
            return dict(directory=str(tmp_path))

        async def interrupt(bridge, tx):
            assert (
                bridge.get("live_set tracks 1 devices", "name")[-1]["$id"]
                == tx["owned"]
            )
            raise error("write interrupted")

        monkeypatch.setattr(b, "capture", capture)
        monkeypatch.setattr(automation, "record", interrupt)
        spec = dict(kind="automation", track=1, **lane())
        with pytest.raises(error, match="write interrupted"):
            asyncio.run(edits.audition_edit(b, spec, 1, 1, "try attenuation"))
        assert b.fingerprint() == before
        assert b.observe_lane is None and b.automation_pass is None
