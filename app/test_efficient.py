"""Guard compact projections, cache invalidation and local history."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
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
