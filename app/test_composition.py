import asyncio
import base64
import copy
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


CLONE = dict(
    op="clone", track=1, name="Echo", alias="echo", clips="all", automation="preserve"
)
SEND = dict(op="send", track="echo", name="Send A", index=0, value=0.53)


@pytest.fixture
def clone_session(session, monkeypatch):
    # The upstream fake lacks duplicate_track and frozen/send metadata.
    b, sim, call = session
    for t in sim.song.tracks:
        t.is_frozen = False
        t.group_track = None
        for send in t.mixer_device.sends:
            send.is_enabled = True

    def duplicate(song, index):
        song.tracks.insert(index + 1, copy.deepcopy(song.tracks[index]))

    monkeypatch.setattr(type(sim.song), "duplicate_track", duplicate, raising=False)
    return session


def test_many_clones_and_original_indices(clone_session):
    b, sim, call = clone_session
    other = sim.song.tracks[2]
    ops = [
        dict(CLONE, track=2, alias="audio"),
        CLONE,
        SEND,
        dict(op="set", track=2, field="name", value="Renamed original"),
        dict(MORE, track="echo"),
    ]
    stamp = b.fingerprint()
    plan = call(operations=ops)
    assert plan["aliases"] == {"echo": 2, "audio": 4}
    assert b.fingerprint() == stamp
    r = call(operations=ops, dry_run=False, revision=plan["revision"])
    assert r["verified"], r
    assert sim.song.tracks[3] is other and other.name == "Renamed original"
    assert sim.song.tracks[2].mixer_device.sends[0].value == 0.53
    assert sim.song.tracks[1].mixer_device.sends[0].value == 0
    assert len(sim.song.tracks[2].arrangement_clips) == 2
    assert call("rollback", ticket=r["ticket"])["verified"]
    assert b.fingerprint() == stamp


def test_strip_only_clone_clips(clone_session):
    b, sim, call = clone_session
    source = sim.song.tracks[1]
    original = source.create_midi_clip(0, 8)
    stamp = b.fingerprint()
    phrase = dict(MORE, track="echo", bar=1)
    with pytest.raises(ToolError, match="Occupied"):
        call(operations=[CLONE, phrase])
    ops = [dict(CLONE, clips="empty"), phrase]
    r = call(operations=ops, dry_run=False, revision=call(operations=ops)["revision"])
    assert r["verified"], r
    assert source.arrangement_clips == [original]
    assert len(sim.song.tracks[2].arrangement_clips) == 2
    assert call("rollback", ticket=r["ticket"])["verified"]
    assert b.fingerprint() == stamp


def test_clone_preflight_guards(clone_session):
    b, sim, call = clone_session
    t = sim.song.tracks[1]
    for key in ("arm", "is_foldable", "is_frozen", "solo"):
        setattr(t, key, True)
        with pytest.raises(ToolError):
            call(operations=[CLONE])
        setattr(t, key, False)
    with pytest.raises(ToolError, match="Send name"):
        call(operations=[CLONE, dict(SEND, name="Wrong")])
    t.mixer_device.sends[0].automation_state = 1
    with pytest.raises(ToolError, match="automated"):
        call(operations=[CLONE, SEND])
    t.clip_slots[0].has_clip = True
    with pytest.raises(ToolError, match="Session"):
        call(operations=[CLONE])
    assert not list(b.folder.iterdir())


def test_clone_session_material_blocks_delete(clone_session):
    b, sim, call = clone_session
    r = call(
        operations=[CLONE], dry_run=False, revision=call(operations=[CLONE])["revision"]
    )
    assert r["verified"], r
    sim.song.tracks[2].clip_slots[0].has_clip = True
    with pytest.raises(ToolError, match="Session"):
        call("rollback", ticket=r["ticket"])
    assert len(sim.song.tracks) == 4


@pytest.mark.parametrize("fault", [ValueError, asyncio.CancelledError])
def test_solo_cleanup_after_failure(session, monkeypatch, fault):
    b, sim, _ = session
    initial = b.fingerprint()

    async def failed(*args):
        assert [t.solo for t in sim.song.tracks] == [False, True, True]
        raise fault("stopped")

    monkeypatch.setattr(b, "capture", failed)
    with pytest.raises(fault, match="stopped"):
        asyncio.run(api.track_ops.solo_capture(b, [1, 2], 1, 1, 0, 0))
    assert initial == b.fingerprint()
    sim.song.tracks[0].solo = True
    with pytest.raises(RuntimeError, match="Existing solo"):
        asyncio.run(api.track_ops.solo_capture(b, [1], 1, 1, 0, 0))
    assert sim.song.tracks[0].solo


def test_solo_partial_setup_and_external_edit(session, monkeypatch):
    b, sim, _ = session
    real = api.edits.set_value

    def fail_after_write(bridge, path, value, field):
        real(bridge, path, value, field)
        if value:
            raise RuntimeError("lost acknowledgement")

    monkeypatch.setattr(api.edits, "set_value", fail_after_write)
    with pytest.raises(RuntimeError, match="acknowledgement"):
        asyncio.run(api.track_ops.solo_capture(b, [2], 1, 1, 0, 0))
    assert not any(t.solo for t in sim.song.tracks)
    monkeypatch.setattr(api.edits, "set_value", real)

    async def outside(*args):
        sim.song.tracks[1].solo = True

    monkeypatch.setattr(b, "capture", outside)
    with pytest.raises(RuntimeError, match="changed"):
        asyncio.run(api.track_ops.solo_capture(b, [2], 1, 1, 0, 0))
    assert [t.solo for t in sim.song.tracks] == [False, True, False]


def test_simpler_optional_controls_are_narrowly_scoped():
    import track_ops as t

    def profile(extra):
        device = dict(
            class_name="OriginalSimpler",
            parameters=[dict(name="Volume", value=0.4), *extra],
        )
        banks = t.optional_envelopes([device])
        return dict(sound=device, banks=banks)

    fields = [
        dict(name=k, value=0, automation_state=0) for k in sorted(t._ENVELOPE_FIELDS)
    ]
    assert t.matching_sound(profile(fields), profile([]))
    assert not t.matching_sound(profile(fields[:-1]), profile([]))
    changed = copy.deepcopy(fields)
    changed[0]["value"] = 1
    assert not t.matching_sound(profile(fields), profile(changed))
    changed[0]["automation_state"] = 1
    assert not t.matching_sound(profile(changed), profile([]))


def test_native_clone_conflict_reports_partial(clone_session, monkeypatch):
    b, sim, call = clone_session
    original = type(sim.song).duplicate_track

    def outside(song, index):
        original(song, index)
        song.tracks[index + 1].mute = True

    monkeypatch.setattr(type(sim.song), "duplicate_track", outside)
    ops = [CLONE]
    args = dict(
        operations=ops, dry_run=False, revision=call(operations=ops)["revision"]
    )
    result = call(**args)
    assert not result["verified"] and "uncertain" in result["recovery"]
    assert call(**args) == result and len(sim.song.tracks) == 4
    assert sim.song.tracks[2].mute and not sim.song.tracks[1].mute
