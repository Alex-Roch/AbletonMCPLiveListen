"""Protocol-level edit checks. FakeLive is never used for judgments about sound."""

import asyncio
import json
import pytest
import companion  # noqa: F401  Configure the pinned upstream before importing demo.
from demo import simulated
import edits
from listening import Range

NOTES = [dict(pitch=72, velocity=88, start_time=0.5, duration=0.5)]


@pytest.mark.parametrize(
    "field,value",
    [("pitch", 128), ("velocity", 0), ("start_time", -1), ("duration", 4)],
)
def test_bad_note(field, value):
    with pytest.raises(RuntimeError):
        edits.phrase([{**NOTES[0], field: value}], 4)
    with pytest.raises(RuntimeError):
        edits.phrase(NOTES * 2, 4)


def test_new_objects_and_conflicts(tmp_path, monkeypatch):
    with simulated(tmp_path / "sim") as (b, sim):

        async def capture(*args, **kwargs):
            return dict(directory=str(tmp_path))

        monkeypatch.setattr(b, "capture", capture)
        monkeypatch.setattr(edits, "compare", lambda *a, **k: {})

        def run(bar=1, **spec):
            pair = asyncio.run(edits.audition_edit(b, spec, bar, 1, "test"))
            return json.loads((b.folder / (pair["ticket"] + ".json")).read_text())

        start = b.fingerprint()
        instrument = run(
            kind="instrument", name="Test", instrument="Operator", notes=NOTES
        )
        i = instrument["spec"]["track"]
        with pytest.raises(RuntimeError, match="Occupied"):
            run(kind="midi", track=i, name="Conflict", notes=NOTES)
        midi = run(2, kind="midi", track=i, name="Next", notes=NOTES)
        assert b.notes(i, 1)["notes"][0]["pitch"] == 72
        effect = run(kind="effect", track=i, effect="Reverb")
        with pytest.raises(RuntimeError, match="Changed"):
            edits.restore(b, midi)
        edits.restore(b, effect)
        edits.restore(b, midi)
        edits.restore(b, instrument)
        assert b.fingerprint() == start


def test_parameter(tmp_path):
    with simulated(tmp_path / "sim") as (b, sim):
        p = sim.song.tracks[1].devices[0].parameters[0]
        p.is_enabled = True
        current = p.value
        v = p.max if current != p.max else p.min
        spec = dict(
            kind="parameter", track=1, device=0, parameter=0, name=p.name, value=v
        )
        span = Range(1, 1, 120)
        for overrides in (
            dict(name="Unknown"),
            dict(value=p.max + 5),
            dict(value=current),
        ):
            with pytest.raises(RuntimeError):
                edits.prepare(b, {**spec, **overrides}, span)
        p.automation_state = 1
        with pytest.raises(RuntimeError):
            edits.prepare(b, spec, span)
        p.automation_state = 0
        tx = dict(
            spec=spec,
            song=b.song()["$id"],
            set=str(b.expected),
            initial=b.fingerprint(),
            view=b.state()["view"],
            before=edits.prepare(b, spec, span),
        )
        edits.apply(b, tx)
        tx["after"] = edits.readback(b, tx)
        tx["state"] = b.fingerprint()
        assert p.value == v
        edits.restore(b, tx)
        assert p.value == current


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
def test_interrupted_capture(tmp_path, monkeypatch, failure):
    with simulated(tmp_path / "sim") as (b, sim):
        original = b.fingerprint()
        calls = []

        async def capture(*args, **kwargs):
            calls.append(args)
            if len(calls) == 2:
                raise failure("interrupted")
            return dict(directory=str(tmp_path))

        monkeypatch.setattr(b, "capture", capture)
        spec = dict(kind="instrument", instrument="Operator", name="Test", notes=NOTES)
        with pytest.raises(failure, match="interrupted"):
            asyncio.run(edits.audition_edit(b, spec, 1, 1, "Cancellation"))
        assert b.fingerprint() == original
