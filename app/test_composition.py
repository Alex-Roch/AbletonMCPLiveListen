import asyncio
import base64
import io
import json
from pathlib import Path
from unittest.mock import Mock
import uuid

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError
import companion as api
from demo import simulated
from listening import resampled, encode_previews

PART = dict(
    op="part",
    alias="lead",
    instrument="Operator",
    name="First",
    bar=1,
    bars=2,
    notes=[[60, 0.25, 0.5, 87], [72, 1, 0.5, 89]],
)
MORE = dict(
    op="part",
    name="Answer",
    track="lead",
    bar=3,
    bars=1,
    repeat=2,
    notes=[dict(pitch=64, start_time=0, duration=0.25, velocity=70)],
)


@pytest.fixture
def session(tmp_path, monkeypatch):
    with simulated(tmp_path / "sim") as (b, sim):
        token = uuid.uuid4().hex
        b.folder = tmp_path / token / "evidence"
        b.folder.mkdir(parents=True)
        monkeypatch.setattr(api, "live", lambda: b)
        monkeypatch.setattr(api, "bind", lambda bridge, session: bridge)

        def call(tool="compose_batch", **kw):
            if tool == "compose_batch":
                kw = dict(
                    {"intent": "test", "operations": [PART, MORE], "request_id": "one"},
                    **kw,
                )
            args = dict(session=token, **kw)
            return json.loads(
                asyncio.run(api.app.call_tool(tool, args)).content[0].text
            )

        yield b, sim, call


def test_plan_edit_replay_and_restore(session):
    b, sim, call = session
    stamp = b.fingerprint()
    plan = call()
    assert (
        plan["steps"] == 3 and b.fingerprint() == stamp and not list(b.folder.iterdir())
    )
    args = dict(dry_run=False, revision=plan["revision"])
    result = call(**args)
    assert result["verified"] and result["captures"] == 0
    assert (
        len(
            b.get(
                f"live_set tracks {result['aliases']['lead']} arrangement_clips", "name"
            )
        )
        == 3
    )
    assert call(**args)["replayed"]
    with pytest.raises(ToolError, match="different plan"):
        call(**args, intent="different")
    assert call("rollback", ticket=result["ticket"])["verified"]
    assert b.fingerprint() == stamp and call(**args)["rolled_back"]


@pytest.mark.parametrize(
    "bad",
    [
        dict(MORE, bar=2),
        dict(MORE, track="missing"),
        dict(PART, alias="second", instrument="Fake Synth"),
        dict(op="set", field="volume", track="lead", value=1.1),
        dict(MORE, notes=[[60, 3.8, 0.5, 70]]),
        dict(PART, bar=6),
    ],
)
def test_preflight_refuses_conflicts(session, bad):
    b, _, call = session
    stamp = b.fingerprint()
    with pytest.raises(ToolError, match="Operation 2"):
        call(operations=[PART, bad])
    assert not list(b.folder.iterdir()) and stamp == b.fingerprint()


def test_stale_plan_and_pending_guard(session):
    b, sim, call = session
    plan = call()
    sim.song.tracks[0].name = "Other musician"
    with pytest.raises(ToolError, match="Stale"):
        call(dry_run=False, revision=plan["revision"])
    (b.folder / ("a" * 32 + "-pair.json")).touch()
    with pytest.raises(ToolError, match="pending"):
        call()


def test_deferred_control_failure_rolls_back(session):
    b, _, call = session
    stamp = b.fingerprint()
    ops = [
        PART,
        dict(
            op="controls",
            track="lead",
            device=0,
            parameters=[dict(index=1, name="Unavailable", value=0.8)],
        ),
    ]
    plan = call(operations=ops)
    result = call(operations=ops, dry_run=False, revision=plan["revision"])
    assert not result["verified"] and "Verified restored" in result["recovery"]
    assert b.fingerprint() == stamp


def test_later_change_blocks_whole_rollback(session):
    b, sim, call = session
    result = call(dry_run=False, revision=call()["revision"])
    sim.song.tracks[0].name = "Human"
    stamp = b.fingerprint()
    with pytest.raises(ToolError, match="changed"):
        call("rollback", ticket=result["ticket"])
    assert b.fingerprint() == stamp


def test_interruption_and_replay(session, monkeypatch):
    b, _, call = session
    stamp = b.fingerprint()
    snapshot = api.composition.snapshot

    def interrupted(b, tx, spec, song):
        if tx["steps"]:
            raise ConnectionError("offline")
        return snapshot(b, tx, spec, song)

    monkeypatch.setattr(api.composition, "snapshot", interrupted)
    args = dict(dry_run=False, revision=call()["revision"])
    result = call(**args)
    assert (
        not result["verified"] and call(**args) == result and b.fingerprint() == stamp
    )


@pytest.mark.parametrize("choice", ["keep", "revert"])
def test_grouped_comparison(session, monkeypatch, choice):
    b, _, call = session
    stamp = b.fingerprint()
    takes = []

    async def capture(*args, **kwargs):
        takes.append(args)
        return dict(directory=str(b.folder / uuid.uuid4().hex / "audio"))

    monkeypatch.setattr(b, "capture", capture)
    monkeypatch.setattr(api.composition, "compare", lambda *args, **kwargs: {})
    monkeypatch.setattr(api.efficient, "compact", lambda pair: {})
    monkeypatch.setattr(api.retention, "rotate", Mock(return_value={}))
    plan = call(mode="mix")
    assert plan["captures"] == 2 and not takes
    result = call(mode="mix", dry_run=False, revision=plan["revision"])
    assert len(takes) == 2 and api.pending(b) == [result["ticket"]]
    assert (
        call(
            "decision",
            ticket=result["ticket"],
            choice=choice,
            heard="simulation",
            confidence="unrated",
        )["decision"]
        == choice
    )
    assert not api.pending(b)
    if choice == "keep":
        assert call("rollback", ticket=result["ticket"])["verified"]
    assert call(mode="mix")["rolled_back"] and b.fingerprint() == stamp


def test_duplicate_names_and_color_guard(session):
    b, sim, call = session
    sim.song.tracks[0].name = sim.song.tracks[1].name = "Twin"
    plan = call(
        operations=[
            dict(op="set", track=i, field="name", value=str(i)) for i in range(2)
        ]
    )
    assert [(t["track"], t["target"]) for t in plan["plan"]] == [
        (0, "Twin"),
        (1, "Twin"),
    ]
    result = call(dry_run=False, revision=call()["revision"])
    sim.song.tracks[0].color_index = 25
    with pytest.raises(ToolError, match="changed"):
        call("rollback", ticket=result["ticket"])
    assert len(b.get("live_set tracks", "name")) == result["aliases"]["lead"] + 1


def test_loud_pair_common_gain_and_originals(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    token = uuid.uuid4().hex
    ticket = uuid.uuid4().hex
    root = tmp_path / token / "evidence"
    pair = {"ticket": ticket}
    for k, gain in (("a", 0.6), ("b", 1.2)):
        folder = root / uuid.uuid4().hex / "audio"
        folder.mkdir(parents=True)
        (folder / "quality.json").write_text("{}")
        sf.write(folder / "range.wav", np.full((2400, 2), gain), 24000, subtype="FLOAT")
        pair[k] = dict(directory=str(folder))
    (root / (ticket + "-pair.json")).write_text(json.dumps(pair))
    paths = [Path(pair[k]["directory"]) / "range.wav" for k in ("a", "b")]
    before = [p.read_bytes() for p in paths]
    a, b, msg = asyncio.run(api.hear(token, ticket=ticket))
    levels = json.loads(msg.text)
    assert levels["preview_gain_db"] < 0 and levels["headroom_db"] == 1
    x, y = [sf.read(io.BytesIO(base64.b64decode(f.data)))[0] for f in (a, b)]
    assert np.allclose(2 * x, y, atol=4e-5) and np.max(y) < 0.9
    assert before == [p.read_bytes() for p in paths]


def test_preview_silence_nonfinite():
    assert (
        encode_previews([resampled(np.zeros((100, 2)), 44100)])[1]["preview_gain_db"]
        == 0
    )
    with pytest.raises(RuntimeError):
        resampled(np.array([np.nan]), 48000)


def test_audio_error_keeps_take(monkeypatch):
    async def capture(*args):
        return {"take": "saved"}

    async def fail(*args, **kwargs):
        raise ValueError("conversion failed")

    monkeypatch.setattr(api, "listen", capture)
    monkeypatch.setattr(api, "hear", fail)
    monkeypatch.setattr(api.efficient, "take_summary", lambda t: t)
    (message,) = asyncio.run(api.listen_preview("session", 1, 2))
    result = json.loads(message.text)
    assert result["take"] == "saved" and result["audio_error"] == "conversion failed"


def test_changed_sample_blocks_apply(session, tmp_path):
    b, _, call = session
    path = tmp_path / "voice.wav"
    sf.write(path, np.zeros(44100), 44100)
    ops = [dict(PART, instrument="Simpler", voice={"path": str(path)})]
    plan = call(operations=ops)
    sf.write(path, np.ones(44100) * 0.1, 44100)
    with pytest.raises(ToolError, match="Stale"):
        call(operations=ops, dry_run=False, revision=plan["revision"])
    assert not list(b.folder.iterdir())
