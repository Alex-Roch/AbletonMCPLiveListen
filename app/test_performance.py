"""Coverage of shorter A takes, page revisions and optional discovery."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import numpy as np
import soundfile as sf
import pytest
import companion as api
import efficient as e
from listening import Range, excerpt, compare


def recording(tmp_path, span, name):
    rate = 24000
    raw = tmp_path / (name + ".wav")
    n = round(rate * span.seconds(span.length))
    frames = np.random.default_rng(777).normal(0, 0.1, (n, 2))
    sf.write(raw, frames, rate, subtype="PCM_24")
    folder = tmp_path / name / "audio"
    report = excerpt(raw, span, folder, span.first, 1, "Live", verified=sf.info(raw))
    return dict(directory=str(folder), report=report)


@pytest.fixture
def session(tmp_path):
    f = tmp_path / "copy.als"
    f.touch()
    s = dict.fromkeys(
        "record_mode is_playing session_record back_to_arranger punch_in punch_out re_enable_automation_enabled".split(),
        False,
    )
    s.update({"file_path": str(f), "$id": 33})
    b = SimpleNamespace(
        folder=tmp_path,
        expected=f,
        song=lambda: s,
        fingerprint=Mock(return_value="base"),
        audio_bytes=lambda: 0,
    )
    first = Range(1, 4, 120, tail=1)
    parent = recording(tmp_path, first, "parent")
    key = e.identity(b, 1, 4, 1, 1, "base")
    b.mix_cache = e.entry(key, parent)

    async def capture(*args):
        raise AssertionError("needs fresh capture")

    b.capture = capture
    ctx = e.reuse_enabled.set(True)
    try:
        yield b, parent
    finally:
        e.reuse_enabled.reset(ctx)


def test_cached_subrange_preserves_tail_and_revert(session):
    b, parent = session

    def short():
        return asyncio.run(e.baseline(b, 2, 2, 1, 1))

    result = short()
    assert result["reused"] and result["report"]["context_take"] == "parent"
    assert result["report"]["requested_beats"] == [4, 12]
    assert result["report"]["capture_beats"] == [0, 17]
    x, _ = sf.read(b.folder / "parent/audio/range.wav")
    path = Path(result["directory"])
    assert np.array_equal(sf.read(path / "range.wav")[0], x[48000:144000])
    assert np.array_equal(sf.read(path / "with-tail.wav")[0], x[48000:156000])
    assert json.loads((path / "quality.json").read_text())["capture_seconds"] == 0
    changed = recording(b.folder, Range(2, 2, 120, tail=1), "changed")
    assert compare(path, b.folder / "changed/audio")["lag_frames"] == 0
    e.offer(b, dict(ticket="x", b=changed), "changed")
    e.decided(b, "x", "revert")
    assert short()["directory"] == str(path)
    assert asyncio.run(e.baseline(b, 1, 4, 1, 1))["directory"] == parent["directory"]
    e.offer(b, dict(ticket="y", b=changed), "changed")
    e.decided(b, "y", "keep")
    b.fingerprint.return_value = "changed"
    assert short()["directory"] == changed["directory"]
    with pytest.raises(AssertionError, match="fresh"):
        asyncio.run(e.baseline(b, 1, 4, 1, 1))


@pytest.mark.parametrize(
    "cause", ["start", "end", "tail", "corrupt", "media", "missing", "expired", "state"]
)
def test_unsafe_subrange_never_reused(session, cause, monkeypatch):
    b, parent = session
    args = (1, 2, 1, 0)
    if cause == "start":
        args = (2, 2, 0, 0)
    if cause == "end":
        args = (1, 5, 1, 0)
    if cause == "tail":
        args = (1, 4, 1, 2)
    if cause == "corrupt":
        (b.folder / "parent/audio/with-tail.wav").write_bytes(b"corrupt")
    if cause == "state":
        b.fingerprint.return_value = "different"
    if cause == "expired":
        monkeypatch.setattr(e, "TTL", 0)
    if cause in ("media", "missing"):
        src = b.folder / "parent.wav"
        b.media_paths = [str(src)]
        b.mix_cache = e.entry(e.identity(b, 1, 4, 1, 1, "base"), parent)
        if cause == "missing":
            src.unlink()
        else:
            src.write_bytes(b"new")
    with pytest.raises(AssertionError, match="fresh"):
        asyncio.run(e.baseline(b, *args))


def test_page_resets_and_delta():
    b = SimpleNamespace()
    rows = [dict(index=i, name=str(i), value=0) for i in range(3)]

    def page(since=None, scope="notes", offset=0):
        return e.page(b, scope, rows, ["index", "name", "value"], offset, 2, since)

    original = page()
    rev = original["revision"]
    assert not original["delta"]
    assert page(rev) == dict(delta=True, revision=rev, rows=[])
    rows[1]["value"] = 7
    assert page(rev)["rows"] == [[1, "1", 7]]
    assert not page(rev, scope="other")["delta"]
    assert not page(rev, offset=1)["delta"]
    rows.reverse()
    assert not page(rev)["delta"]
    rows.reverse()
    for _ in range(18):
        page()
    assert not page(rev)["delta"] and len(b.pages) == 16


def test_compact_numbers_preserve_fraction_and_types():
    row = dict(pitch=60.0, velocity=94.5, muted=False)
    result = e.table([row], list(row), 0, 1)
    assert json.dumps(result["rows"]) == "[[60, 94.5, false]]"
    assert type(row["pitch"]) is float


def test_discovery(monkeypatch):
    monkeypatch.setenv("AMLL_PROFILE", "core")

    def names():
        return {x.name for x in asyncio.run(api.app.list_tools())}

    assert names() == e.CORE
    assert {"hear", "decision", "remix_status", "rollback"} <= names()
    monkeypatch.delenv("AMLL_PROFILE")
    assert names() > e.CORE and "try_plugin" in names()
