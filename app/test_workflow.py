"""Windows file lifecycle tests. All files here live under pytest's private folder."""

import asyncio
import gzip
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import uuid
from unittest.mock import Mock

import pytest
import companion as c
import retention as r
from demo import simulated
from listening import save


@pytest.fixture
def original(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "RUNS", tmp_path / "sessions")
    monkeypatch.setattr(c, "clean_window", lambda path: None)
    monkeypatch.setattr(c, "close", lambda: None)
    with simulated(tmp_path / "sim") as (b, sim):
        monkeypatch.setattr(c, "live", lambda: b)
        monkeypatch.setattr(
            os,
            "startfile",
            lambda p, _: setattr(sim.song, "file_path", p),
            raising=False,
        )
        yield b.expected, sim.song


def test_prepare_and_resume(original):
    src, song = original
    data = src.read_bytes()
    assert "prepare_remix" in asyncio.run(c.remix_status())["next_step"]
    reply = asyncio.run(c.prepare_remix())
    copy = Path(reply["verified_copy"])
    assert copy.parent == src.parent and not src.samefile(copy)
    assert copy.read_bytes() == data and c.session_for(copy) == reply["session"]
    copy.write_bytes(b"kept edit")
    assert asyncio.run(c.remix_status())["session"] == reply["session"]
    with pytest.raises(RuntimeError):
        asyncio.run(c.prepare_remix())
    song.file_path = str(src)
    assert src.read_bytes() == data and asyncio.run(c.remix_status())["protected"]
    src.write_bytes(b"changed")
    song.file_path = str(copy)
    assert asyncio.run(c.remix_status())["protected"]


@pytest.mark.parametrize(
    "problem", ["dirty", "playing", "recording", "unsaved", "collision"]
)
def test_no_unsafe_open(original, monkeypatch, problem):
    src, song = original
    start = Mock()
    monkeypatch.setattr(os, "startfile", start)
    if problem == "dirty":
        monkeypatch.setattr(c, "clean_window", Mock(side_effect=RuntimeError("dirty")))
    if problem == "recording":
        song.record_mode = True
    if problem == "playing":
        song.is_playing = True
    if problem == "unsaved":
        song.file_path = ""
    if problem == "collision":
        uid = uuid.uuid4()
        monkeypatch.setattr(uuid, "uuid4", lambda: uid)
        src.with_name(f"{src.stem} Remix-{uid.hex[:8]}.als").write_bytes(b"keep")
    before = {p: p.read_bytes() for p in src.parent.glob("*.als")}
    with pytest.raises((RuntimeError, FileExistsError)):
        asyncio.run(c.prepare_remix())
    assert not start.called
    assert {p: p.read_bytes() for p in src.parent.glob("*.als")} == before


def test_retry_and_first_open_guard(original, monkeypatch):
    src, song = original
    start = Mock(side_effect=OSError("cancelled"))
    monkeypatch.setattr(os, "startfile", start)
    for _ in range(2):
        with pytest.raises(OSError):
            asyncio.run(c.prepare_remix())
    (copy,) = src.parent.glob("*Remix-*.als")
    copy.write_bytes(b"unexpected edit")
    song.file_path = str(copy)
    assert asyncio.run(c.remix_status())["protected"]
    assert not (c.RUNS / c.session_for(copy) / "opened.json").exists()


@pytest.fixture
def project(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Exclusive Windows file disposition")
    monkeypatch.delenv("AMLL_KEEP_AUDIO", raising=False)
    base = tmp_path / "Project"
    (base / "Ableton Project Info").mkdir(parents=True)
    (base / "Samples/Recorded").mkdir(parents=True)
    copy = base / "Test.als"
    copy.write_bytes(gzip.compress(b"<Ableton/>"))
    flags = dict.fromkeys(
        "record_mode is_playing session_record back_to_arranger punch_in punch_out".split(),
        False,
    )
    state = dict(file_path=str(copy), **flags)
    b = SimpleNamespace(folder=tmp_path / "evidence", expected=copy, song=lambda: state)
    b.folder.mkdir()
    monkeypatch.setattr(r, "references", lambda b: set())
    return b


def take(b, num, *, existing=False, derived=False):
    folder = b.folder / uuid.uuid4().hex
    audio = folder / "audio"
    audio.mkdir(parents=True)
    raw = (
        b.expected.parent
        / "Samples/Recorded"
        / f"MCP Rec master 0001 [2026-12-20 {num:06}].wav"
    )
    before = r.inventory(b)
    raw.write_bytes(b"raw")
    report = dict(raw=str(raw), raw_sha256=hashlib.sha256(b"raw").hexdigest())
    save(folder / "recorded.json", dict(file_path=str(raw)))
    save(audio / "quality.json", report)
    for name in r.COPIES:
        (audio / name).write_bytes(b"copy")
    if existing:
        before.add(raw)
    r.record(b, folder, report, None if derived else before)
    return dict(directory=str(audio), report=report)


def pair(b, a, after):
    folder = Path(after["directory"])
    for name in r.MATCHED:
        (folder / name).write_bytes(b"matched")
    r.matched(folder)
    token = uuid.uuid4().hex
    save(b.folder / (token + "-pair.json"), dict(ticket=token, a=a, b=after))
    return token


@pytest.mark.parametrize("choice", ["revert", "refine", "keep"])
def test_decision_and_context(project, choice):
    b = project
    a, after = take(b, 1), take(b, 2)
    token = pair(b, a, after)
    summary = r.rotate(b, ticket=token, choice=choice)
    assert summary == dict(freed_bytes=25, skipped=0)
    for t in (a, after):
        folder = Path(t["directory"])
        keep = (t == after) == (choice == "keep")
        assert Path(t["report"]["raw"]).exists() == keep
        assert all((folder / n).exists() == keep for n in r.COPIES)
        assert (folder / "quality.json").is_file()
    assert not any((Path(after["directory"]) / n).exists() for n in r.MATCHED)
    assert (b.folder / (token + "-pair.json")).exists()


def test_rotate_context_and_winner(project):
    b = project
    first, second, third = (take(b, i) for i in range(3))
    for item in [first, second]:
        r.rotate(b, context=item)
    assert not Path(first["report"]["raw"]).exists()
    token = pair(b, second, third)
    r.rotate(b, ticket=token, choice="keep")
    assert Path(second["report"]["raw"]).exists()
    r.rotate(b, context=take(b, 4))
    assert not Path(second["report"]["raw"]).exists()
    assert Path(third["report"]["raw"]).exists()


def test_nested_project(project):
    folder = project.expected.parent
    project.expected = folder / "Versions" / "Draft.als"
    assert r.project_root(project) == folder


@pytest.mark.parametrize(
    "case",
    [
        "referenced",
        "saved",
        "modified",
        "linked",
        "locked",
        "legacy",
        "existing",
        "derived",
        "changed_set",
        "opt_out",
    ],
)
def test_never_delete_uncertain_audio(project, case, monkeypatch):
    b = project
    a = take(b, 1)
    after = take(b, 2, existing=case == "existing", derived=case == "derived")
    raw = Path(after["report"]["raw"])
    token = pair(b, a, after)
    locked = None
    if case == "referenced":
        monkeypatch.setattr(r, "references", lambda _: {raw})
    elif case == "saved":
        (b.expected.parent / "Other.als").write_bytes(gzip.compress(raw.name.encode()))
    elif case == "modified":
        when = raw.stat().st_mtime_ns
        raw.write_bytes(b"new")
        os.utime(raw, ns=(when, when))
    elif case == "linked":
        os.link(raw, b.expected.parent / "shared.wav")
    elif case == "locked":
        locked = raw.open("rb")
    elif case == "legacy":
        (Path(after["directory"]).parent / "owned.json").rename(b.folder / "no-receipt")
    elif case == "changed_set":
        b.song()["is_playing"] = True
    elif case == "opt_out":
        monkeypatch.setenv("AMLL_KEEP_AUDIO", "1")
    try:
        r.rotate(b, ticket=token, choice="revert")
    finally:
        if locked:
            locked.close()
    assert raw.exists() and Path(a["report"]["raw"]).exists()


def test_pending_or_incomplete_never_release(project, monkeypatch):
    b = project
    token = pair(b, take(b, 1), take(b, 2))
    rotate = Mock()
    monkeypatch.setattr(r, "rotate", rotate)
    c.release(b, token, "revert", {"complete": False})
    c.release(b, token, "keep", {})
    assert not rotate.called
