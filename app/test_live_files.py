"""Simulate native Save, changing window identities and saved version transitions."""

import asyncio
import gzip
from types import SimpleNamespace
from unittest.mock import Mock
import uuid
import xml.etree.ElementTree as ET

import pytest
import companion as c
import live_files as lf
import versions as v
from test_versions import fixture, spec
from test_expression import patch

SAVE = (123, "Save Live Set\tCtrl+S", 0)


def test_exact_save_command_only():
    other = [(12, "Save Live Set As...\tCtrl+Shift+S", 0), (34, "Save a Copy...", 0)]
    assert lf.select_save([SAVE] + other) == 123
    for items in (other, [SAVE, SAVE], [(123, SAVE[1], 1)], [(-1, SAVE[1], 0)]):
        with pytest.raises(RuntimeError):
            lf.select_save(items)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / "Test.als"
    path.write_bytes(gzip.compress(fixture(), mtime=0))
    song = dict.fromkeys(
        "record_mode is_playing session_record back_to_arranger punch_in punch_out".split(),
        False,
    )
    song.update({"file_path": str(path), "$id": 3})
    b = SimpleNamespace(expected=path, song=lambda: song, folder=tmp_path / "evidence")
    b.folder.mkdir()
    target = Mock(return_value=(1, "Live", True))
    send = Mock()
    monkeypatch.setattr(lf, "window", target)
    monkeypatch.setattr(lf, "send_save", send)
    monkeypatch.setattr(lf, "save_command", lambda h: 123)
    return b, target, send


@pytest.mark.parametrize(
    "reason", ["playing", "recording", "path", "sha", "window", "id", "command"]
)
def test_checkpoint_guard(setup, monkeypatch, reason):
    b, target, send = setup
    digest = v.sha(b.expected)
    if reason == "playing":
        b.song()["is_playing"] = True
    elif reason == "recording":
        b.song()["record_mode"] = True
    elif reason == "path":
        b.song()["file_path"] = ""
    elif reason == "sha":
        digest = "old"
    elif reason == "window":
        target.side_effect = [target.return_value, (2, "Live", True)]
    elif reason == "id":
        current = b.song()
        b.song = Mock(side_effect=[current, {**current, "$id": 9}])
    elif reason == "command":
        monkeypatch.setattr(lf, "save_command", Mock(side_effect=[123, 456]))
    with pytest.raises(RuntimeError):
        asyncio.run(lf.checkpoint(b, digest))
    send.assert_not_called()


def test_checkpoint_file_verified_and_clean_noop(setup):
    b, target, send = setup

    def update(*args):
        b.expected.write_bytes(gzip.compress(fixture(False), mtime=1))
        target.return_value = (1, "Live", False)

    send.side_effect = update
    for _ in range(2):
        assert asyncio.run(lf.checkpoint(b, v.sha(b.expected))) == v.sha(b.expected)
    send.assert_called_once_with(1, 123)


def test_save_guard_pending(setup, monkeypatch):
    b, _, send = setup
    monkeypatch.setattr(c, "live", lambda: b)
    monkeypatch.setattr(c, "bind", lambda *args: b)
    v.file(b, uuid.uuid4().hex, "stage").touch()
    with pytest.raises(RuntimeError, match="Finish"):
        asyncio.run(c.save_remix("session"))
    send.assert_not_called()


@pytest.mark.parametrize(
    "dimension,note,value", [("pitch", 5, 3), ("bend", None, 1), ("slide", 5, 0.4)]
)
def test_verify_curve(dimension, note, value):
    root = ET.fromstring(patch(dimension, value, note))
    edit = dict(
        dimension=dimension,
        note_id=note,
        track=0,
        clip=0,
        points=[dict(time=t, value=y) for t, y in [(0, 0), (0.4, value), (0.9, 0)]],
    )
    v.verify_curve(root, edit)
    edit["points"][1]["time"] += 0.01
    with pytest.raises(RuntimeError, match="point"):
        v.verify_curve(root, edit)


@pytest.mark.parametrize(
    "choice", ["keep", "refine", "revert", "slow", "changed", "interrupted"]
)
def test_automatic_cycle(setup, monkeypatch, choice):
    b, _, _ = setup
    base = b.expected
    session = uuid.uuid4().hex
    b.song().update(tempo=120, signature_numerator=4, signature_denominator=4)
    b.fingerprint = lambda: "stable"
    b.observe_lane = None

    async def capture(*args):
        if b.observe_lane:
            b.observe_lane[1].extend([[4, 0.625], [5, 0.1]])
        return dict(directory=str(b.folder))

    async def checkpoint(b, prior):
        assert v.sha(b.expected) == prior
        data, _ = v.env.read(b.expected)
        b.expected.write_bytes(
            gzip.compress(
                data.replace(b"<Opaque ", b'<Opaque Saved="1" ', 1)
                if b.expected == base
                else data,
                mtime=77,
            )
        )
        return v.sha(b.expected)

    async def switch(token, path, digest):
        assert token == session and v.sha(path) == digest
        if choice == "slow" and path == base:
            return None
        b.expected = path
        return b

    def control(b, edit):
        _, root = v.env.read(b.expected)
        _, _, meta = v.env.lookup(*v.env.locate(root, 0, 0), "Output")
        return meta, {"$id": 123, "value": 1}

    b.capture = capture
    monkeypatch.setattr(v, "control", control)
    monkeypatch.setattr(v, "compare", lambda *args, **kwargs: {"lag_frames": 0})
    monkeypatch.setattr(lf, "clean_window", lambda p: None)
    monkeypatch.setattr(lf, "checkpoint", checkpoint)
    monkeypatch.setattr(c, "clean_window", lambda p: None)
    monkeypatch.setattr(c, "bind", lambda b, s: b)
    monkeypatch.setattr(c, "open_copy", switch)
    monkeypatch.setattr(c.retention, "rotate", Mock(return_value={}))
    result = asyncio.run(v.stage(b, spec(), 2, 1, "test", v.sha(base), automatic=True))
    ticket = result["ticket"]
    tx = v.load(v.file(b, ticket, "stage"))
    assert tx["base_sha"] == v.sha(base)
    if choice == "changed":
        base.write_bytes(b"human edit")
        with pytest.raises(RuntimeError, match="checkpoint"):
            asyncio.run(c.switch_stage(b, session, tx, forward=True))
        return
    asyncio.run(c.switch_stage(b, session, tx, forward=True))
    version = b.expected
    assert b'Saved="1"' in v.env.read(version)[0]
    if choice == "interrupted":
        monkeypatch.setattr(v, "compare", Mock(side_effect=RuntimeError("alignment")))
        with pytest.raises(RuntimeError, match="alignment"):
            asyncio.run(v.audition(b, ticket))
        choice = "revert"
    else:
        asyncio.run(v.audition(b, ticket))
    assert v.sha(version) != tx["version_sha"]
    assert v.recognize(b.folder, base, version) == version
    if choice == "slow":
        answer = asyncio.run(
            c.finish_stage(b, session, ticket, "revert", "heard", "high")
        )
        assert not answer["complete"] and c.pending(b) == [ticket]
        c.retention.rotate.assert_not_called()
        return
    result = asyncio.run(c.finish_stage(b, session, ticket, choice, "heard", "high"))
    assert result["complete"] and not c.pending(b)
    assert b.expected == (version if choice == "keep" else base)
    if choice != "keep":
        assert result["rollback"]["all_saved_envelopes"]
        with pytest.raises(RuntimeError, match="rejected"):
            v.recognize(b.folder, base, version)
