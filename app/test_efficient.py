"""Guard compact projections, cache invalidation and local history."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from mcp.server.mcpserver.exceptions import ToolError
import companion as api
import efficient as e
from bridge import Bridge
from demo import simulated
from groove import build, render
from listening import Range


def test_cache(tmp_path, monkeypatch):
    src = tmp_path / "Test.als"
    src.write_bytes(b"copy")
    song = dict.fromkeys(
        "record_mode is_playing session_record back_to_arranger punch_in punch_out re_enable_automation_enabled".split(),
        False,
    )
    song.update(file_path=str(src))
    song["$id"] = 1
    n = 0

    async def record(*args):
        nonlocal n
        n += 1
        path = tmp_path / str(n)
        path.mkdir()
        for f in ("range.wav", "quality.json"):
            (path / f).write_bytes(b"ok")
        return dict(directory=str(path))

    b = SimpleNamespace(
        folder=tmp_path,
        expected=src,
        song=lambda: song,
        capture=record,
        fingerprint=Mock(return_value="unchanged"),
    )

    def listen(bar=1, tail=0):
        return asyncio.run(e.baseline(b, bar, 2, 1, tail))

    listen()
    ctx = e.reuse_enabled.set(True)
    try:
        assert not listen().get("reused")
        hit = listen()
        assert hit["reused"] and n == 2
        (Path(hit["directory"]) / "range.wav").write_bytes(b"corrupt")
        assert not listen().get("reused")
        b.fingerprint.return_value = "edited"
        assert not listen().get("reused")
        assert not listen(2).get("reused")
        assert not listen(2, 1).get("reused")
        src.write_bytes(b"resaved")
        assert not listen(2, 1).get("reused")
        song["re_enable_automation_enabled"] = True
        assert not listen(2, 1).get("reused") and not b.mix_cache
        song["re_enable_automation_enabled"] = False
        b.random_notes = True
        assert not listen().get("reused") and not b.mix_cache
        b.random_notes = False
        listen()
        monkeypatch.setattr(e, "TTL", 0)
        assert not listen().get("reused")
        song["record_mode"] = True
        with pytest.raises(RuntimeError):
            listen()
    finally:
        e.reuse_enabled.reset(ctx)


def test_cache_promotes_verified_keep(tmp_path, monkeypatch):
    from cycle import audition, decide

    with simulated(tmp_path / "sim") as (b, sim):
        sim.song.re_enable_automation_enabled = False
        samples = tmp_path / "samples"
        ids = asyncio.run(build(b, samples))
        i = ids["Rim"]
        count = 0

        async def capture(bar, bars, pre, tail):
            nonlocal count
            count += 1
            dest = tmp_path / str(count)
            report = render(
                b, ids, samples, dest, Range(bar, bars, 120, pre=pre, tail=tail)
            )
            return dict(directory=str(dest), report=report)

        monkeypatch.setattr(b, "capture", capture)
        ctx = e.reuse_enabled.set(True)
        try:
            note = b.notes(i, 0)["notes"][1]["note_id"]
            pair = asyncio.run(audition(b, i, 0, note, 1, 2, "fixture"))
            decide(b, pair["ticket"], "keep", "synthetic", "test")
            hit = asyncio.run(e.baseline(b, 1, 2, 1, 0))
            assert hit["reused"] and hit["directory"] == pair["b"]["directory"]
            sim.song.tracks[i].mute = True
            assert not asyncio.run(e.baseline(b, 1, 2, 1, 0)).get("reused")
            assert count == 3
            assert e.recap(b.folder, 1, "test brief")["recent"][0]["decision"] == "keep"
            assert e.recap(b.folder, 1, None)["brief"] == "test brief"
        finally:
            e.reuse_enabled.reset(ctx)


def test_partial_batch_refused():
    b = Bridge.__new__(Bridge)
    b.client = Mock()
    b.client.send_command.return_value = {
        "results": [{"status": "success", "result": {"length": 2, "items": []}}]
    }
    with pytest.raises(RuntimeError, match="Incomplete Live list"):
        b.read_many([("live_set tracks", "name")])
    with pytest.raises(RuntimeError, match="Incomplete Live batch"):
        b.read_many([("live_set tracks", "name")] * 2)


def test_pagination(monkeypatch):
    notes = [dict(note_id=i, pitch=48) for i in range(7)]
    monkeypatch.setattr(
        api,
        "live",
        lambda: SimpleNamespace(
            notes=lambda *args: dict(notes=notes, clip=dict(name="test"))
        ),
    )

    def page(**args):
        return json.loads(
            asyncio.run(api.app.call_tool("clip_notes", dict(track=0, **args)))
            .content[0]
            .text
        )

    assert page(offset=2, limit=1)["rows"][0][:2] == [2, 48]
    assert page(detail=True)["notes"] == notes


def test_compact_midi_keeps_validation(monkeypatch):
    async def trial(session, bar, bars, intent, **spec):
        return {"notes": [n.model_dump() for n in spec["notes"]]}

    monkeypatch.setattr(api, "new_edit", trial)

    def run(notes):
        args = dict(
            track=3,
            session="copy",
            intent="reply",
            name="Answer",
            bar=1,
            bars=1,
            notes=notes,
        )
        return asyncio.run(api.app.call_tool("try_midi", args)).content[0].text

    original = dict(pitch=60, start_time=0.25, duration=0.5, velocity=89)
    row = [60, 0.25, 0.5, 89]
    result = run([row])
    assert result == run([original]) and "\n" not in result
    assert json.loads(result)["notes"] == [original]
    for bad in [
        row[:3],
        [False, 0, 1, 89],
        [128, 0, 1, 89],
        [60, 0, 0, 89],
        [60, 0, 1, 0],
    ]:
        with pytest.raises(ToolError, match="validation"):
            run([bad])


def test_titles_and_constraints():
    schema = {
        "title": "Tool",
        "properties": {
            "title": {"title": "Title", "type": "string"},
            "velocity": {"title": "Velocity", "minimum": 1},
        },
    }
    stripped = e.input_schema(schema)
    assert stripped == {
        "properties": {"title": {"type": "string"}, "velocity": {"minimum": 1}}
    }
    assert schema["title"] == "Tool"


def test_pair_and_single_take_identical(tmp_path, monkeypatch):
    import soundfile as sf
    import numpy as np

    monkeypatch.setattr(api, "RUNS", tmp_path)
    session, ticket = "a" * 32, "b" * 32
    root = tmp_path / session / "evidence"
    pair = dict(ticket=ticket)
    singles = []
    for k, gain in [("a", 0.05), ("b", 0.1)]:
        folder = root / (k * 32) / "audio"
        folder.mkdir(parents=True)
        (folder / "quality.json").write_text("{}")
        sf.write(folder / "range.wav", np.ones((120000, 2)) * gain, 24000)
        pair[k] = dict(directory=str(folder))
        singles.extend(asyncio.run(api.hear(session, k * 32, blocks=2)))
    (root / (ticket + "-pair.json")).write_text(json.dumps(pair))
    args = dict(session=session, ticket=ticket, blocks=2)
    assert asyncio.run(api.app.call_tool("hear", args)).content == singles
    assert len(singles) == 4 and singles[0] != singles[2]
    for extra in (dict(blocks=3), dict(take="a" * 32), dict(file="matched-B.wav")):
        with pytest.raises(RuntimeError):
            asyncio.run(api.hear(**(args | extra)))


def test_combined_fingerprints_and_single_track(tmp_path):
    from bridge import stable

    with simulated(tmp_path / "sim") as (b, _):
        ids = asyncio.run(build(b, tmp_path / "samples"))
        i = ids["Rim"]
        assert stable(b.inspect(track=i)) == stable(b.inspect()["tracks"][i])
        row = b.notes(i, 0)
        for note_id in [None, row["notes"][0]["note_id"]]:
            target = row["clip"]["$id"], note_id
            masked, full = b.fingerprint(target, include_full=True)
            assert full == b.fingerprint() and masked == b.fingerprint(target)
            ticket = b.change(i, 0, note_id, True)
            new_mask, new_full = b.fingerprint(target, include_full=True)
            assert new_mask == masked and new_full != full
            b.revert(ticket)
            assert full == b.fingerprint()
