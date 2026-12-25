# ruff: noqa: F401, F811
"""Finer grids, clearing a section, audio hits and comparing sounds."""

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from MCP_Server import fake_live

import companion as api
import composition
import placing
import sounds
from test_agent_workflow import clips, enabled, spans, write
from test_composition import CLONE, PART, clone_session, session

SR = 44100


@pytest.fixture
def kick(session, tmp_path, monkeypatch):
    """An audio track with a one-shot on every beat of bars 1 to 4."""
    b, sim, call = session
    for name, value in dict(
        gain=0.4, pitch_coarse=0, pitch_fine=0.0, warp_mode=0
    ).items():
        monkeypatch.setattr(fake_live.FakeClip, name, value, raising=False)
    file = tmp_path / "Kick.wav"
    sf.write(file, np.sin(np.arange(SR // 5) / 8), SR)
    b.send_command(
        "lom_call", dict(path="live_set", method="create_audio_track", args=[-1])
    )
    index = len(sim.song.tracks) - 1
    track = sim.song.tracks[index]
    track.name = "Thump"
    write(
        call,
        [dict(op="hits", track="Thump", bar=1, bars=4, grid="x...", path=str(file))],
        "kick",
    )
    return b, sim, call, index, file


def velocities(grid, **kw):
    notes = composition.grid_notes({"42": grid}, 0.25, 4, **kw)
    return [n["velocity"] for n in notes]


def test_digits_are_nine_levels():
    assert velocities("1234 5678 9") == [
        *(14, 28, 42, 56, 71, 85, 99, 113, 127),
        *(14, 28, 42, 56, 71, 85, 99),
    ]
    assert velocities("xXo.") == [90, 115, 55] * 4


def test_vary_is_small_and_repeatable():
    plain, once = velocities("x"), velocities("x", vary=8)
    assert once == velocities("x", vary=8) != plain
    assert all(abs(v - 90) <= 8 for v in once) and len(set(once)) > 4
    assert max(velocities("9", vary=30)) <= 127 and min(velocities("1", vary=30)) >= 1


def test_swing_moves_only_every_second_step():
    a = composition.grid_notes({"42": "x"}, 0.25, 4)
    c = composition.grid_notes({"42": "x"}, 0.25, 4, swing=0.2)
    late = [round(y["start_time"] - x["start_time"], 6) for x, y in zip(a, c)]
    assert late == [0, 0.05] * 8
    ends = [n["start_time"] + n["duration"] for n in c]
    assert all(e <= n["start_time"] for e, n in zip(ends, c[1:]))


def test_hits_place_a_file_on_an_existing_track(kick):
    b, sim, call, index, file = kick
    got = spans(b, index)
    assert [s for s, _ in got] == list(range(16))
    assert all(abs(e - s - 0.4) < 1e-3 for s, e in got)
    before = b.fingerprint()
    # The track's own sound is the default, and dense hits cut each other short.
    r = write(
        call,
        [dict(op="hits", track="Thump", bar=9, bars=1, grid="x..x ..x. .... ...x")],
    )
    new = [s for s in spans(b, index) if s[0] >= 32]
    assert [s for s, _ in new] == [32, 32.75, 33.5, 35.75]
    assert new[-1][1] == pytest.approx(36)  # never rings into the next bar
    assert r["changes"][0]["clips"] == 4
    assert call("rollback")["verified"] and b.fingerprint() == before


def test_hits_refuse_what_they_cannot_do(kick):
    b, sim, call, index, file = kick
    stamp = b.fingerprint()
    base = dict(op="hits", track="Thump", bar=9, bars=1, grid="x...")
    for change, message in (
        (dict(bar=2), "Clear the section first"),
        (dict(grid="xX.."), "own level"),
        (dict(track=0), "Choose an audio track"),
        (dict(clip=0, path=str(file)), "either clip or path"),
        (dict(clip=99), "out of bounds"),
        (dict(path=str(file) + "x"), "absolute local"),
    ):
        with pytest.raises(ToolError, match=message):
            call(operations=[dict(base, **change)], request_id=message)
    assert b.fingerprint() == stamp


def test_replace_a_pattern_and_roll_back(kick):
    b, sim, call, index, file = kick
    before = b.scan()
    r = write(
        call,
        [
            dict(op="clear", track="Thump", bar=1, bars=1),
            dict(op="clear", track="Thump", bar=3, bars=1),
            dict(op="hits", track="Thump", bar=1, bars=1, grid="x.....x...x....."),
        ],
    )
    assert [s for s, _ in spans(b, index)] == [0, 1.5, 2.5, 4, 5, 6, 7, 12, 13, 14, 15]
    old = sim.song.tracks[-1]
    assert old.name == "(old) Thump" and [s for s, _ in spans(b, index + 1)] == [
        *(0, 1, 2, 3),
        *(8, 9, 10, 11),
    ]
    assert old.mixer_device.volume.value and r["changes"][0]["moved_to"] == old.name
    back = call("rollback")
    assert back["verified"] and "renumbered" in back["note"]
    after = b.scan()
    for state in (before, after):
        for t in state["tracks"]:
            for c in t["clips"]:
                c.pop("$id")
                c.get("source", {}).pop("$id", None)
    assert after == before


def test_a_later_clear_reuses_the_old_track(kick):
    b, sim, call, index, file = kick
    write(call, [dict(op="clear", track="Thump", bar=1, bars=1)], "a")
    count = len(sim.song.tracks)
    held = b.scan()
    write(call, [dict(op="clear", track="Thump", bar=2, bars=1)], "b")
    assert len(sim.song.tracks) == count
    assert len(clips(b, index)) == 8 and len(clips(b, index + 1)) == 8
    assert call("rollback")["verified"]
    assert [len(t["clips"]) for t in b.scan()["tracks"]] == [
        len(t["clips"]) for t in held["tracks"]
    ]


def test_clear_works_for_midi_and_frees_the_bars(session):
    b, sim, call = session
    r = write(call, [PART], "a")
    lead = r["aliases"]["lead"]
    write(
        call,
        [
            dict(op="clear", track=lead, bar=1, bars=2),
            dict(
                op="part", track=lead, name="New", bar=1, bars=2, notes=[[50, 0, 1, 80]]
            ),
        ],
        "b",
    )
    assert [c["name"] for c in clips(b, lead)] == ["New"]
    assert call("rollback")["verified"]
    assert [c["name"] for c in clips(b, lead)] == ["First"]


def test_clear_refuses_edges_and_empty_bars(kick):
    b, sim, call, index, file = kick
    for op, message in (
        (dict(op="clear", track="Thump", bar=20, bars=2), "nothing to clear"),
        (dict(op="clear", track="missing", bar=1, bars=2), "missing"),
    ):
        with pytest.raises(ToolError, match=message):
            call(operations=[op], request_id=message)
    with pytest.raises(ToolError, match="before writing"):
        call(
            operations=[
                dict(op="hits", track="Thump", bar=9, bars=1, grid="x"),
                dict(op="clear", track="Thump", bar=1, bars=1),
            ],
            request_id="order",
        )


def test_failed_clear_leaves_the_clips_alone(kick, monkeypatch):
    b, sim, call, index, file = kick
    before = b.fingerprint()
    monkeypatch.setattr(placing, "matching", lambda *a, **k: False)
    r = call(
        operations=[dict(op="clear", track="Thump", bar=1, bars=1)],
        request_id="bad",
        apply=True,
    )
    assert not r["verified"] and "Verified restored" in r["recovery"], r
    assert b.fingerprint() == before


def test_changed_store_blocks_rollback(kick):
    b, sim, call, index, file = kick
    write(call, [dict(op="clear", track="Thump", bar=1, bars=1)], "a")
    sim.song.tracks[-1].arrangement_clips[0].name = "mine now"
    with pytest.raises(ToolError, match="[Cc]hanged"):
        call("rollback")
    assert len(clips(b, index + 1)) == 4


def test_long_sounds_stay_inside_the_section(kick, tmp_path):
    b, sim, call, index, file = kick
    long = tmp_path / "Boom.wav"
    sf.write(long, np.sin(np.arange(SR * 3) / 8), SR)  # six beats
    write(
        call,
        [dict(op="hits", track="Thump", bar=5, bars=2, grid="x...", path=str(long))],
    )
    assert spans(b, index)[16:] == [(16 + i, pytest.approx(17 + i)) for i in range(8)]
    write(
        call,
        [
            dict(
                op="hits",
                track="Thump",
                bar=9,
                bars=2,
                grid="x",
                step=4,
                path=str(long),
            )
        ],
        "whole bars",
    )
    assert spans(b, index)[24:] == [
        (32, pytest.approx(36)),
        (36, pytest.approx(40)),
    ]


def test_live_may_name_an_untitled_track_after_its_first_hit(kick, monkeypatch):
    b, sim, call, index, file = kick
    b.send_command(
        "lom_call", dict(path="live_set", method="create_audio_track", args=[-1])
    )
    track = sim.song.tracks[-1]
    track.name = "9-Audio"
    make = type(track).create_audio_clip

    def named(self, path, at):
        self.name = "9-Kick"
        return make(self, path, at)

    monkeypatch.setattr(type(track), "create_audio_clip", named)
    ops = [dict(op="hits", track="9-Audio", bar=1, bars=1, grid="x.", path=str(file))]
    ops.append(dict(ops[0], bar=2))
    assert len(write(call, ops)["changes"]) == 2
    ops = [dict(op="clear", track=len(sim.song.tracks) - 1, bar=1, bars=1)]
    ops += [
        dict(op="hits", track=ops[0]["track"], bar=1, bars=1, grid=g) for g in ("x",)
    ]
    write(call, ops, "again")


@pytest.mark.parametrize("bars", [(2, 1), (1, 2)])
def test_a_second_section_never_covers_older_clips(kick, bars):
    b, sim, call, index, file = kick
    write(call, [dict(op="clear", track="Thump", bar=1, bars=1)], "a")
    write(
        call,
        [dict(op="hits", track="Thump", bar=1, bars=1, grid="x", path=str(file))],
        "again",
    )
    older = b.scan()["tracks"][index + 1]["clips"]
    write(call, [dict(op="clear", track="Thump", bar=n, bars=1) for n in bars], "b")
    kept = b.scan()["tracks"][index + 1]["clips"]
    assert [c for c in older if c not in kept] == []
    assert sum(len(clips(b, i)) for i in (index, index + 1, index + 2)) == 32
    assert call("rollback")["verified"]
    assert b.scan()["tracks"][index + 1]["clips"] == older


def test_copy_never_covers_clips_cleared_in_the_same_batch(kick):
    b, sim, call, index, file = kick
    write(call, [dict(op="clear", track="Thump", bar=1, bars=1)], "a")
    write(
        call,
        [dict(op="hits", track="Thump", bar=1, bars=1, grid="x.", path=str(file))],
        "again",
    )
    stamp = b.fingerprint()
    ops = [
        dict(op="clear", track="Thump", bar=2, bars=1),
        dict(op="copy", bar=1, bars=1, to_bar=2),
    ]
    with pytest.raises(ToolError, match="(old).*already has a clip.*list the tracks"):
        call(operations=ops, request_id="b", apply=True)
    assert b.fingerprint() == stamp
    ops[1]["tracks"] = ["Thump"]
    write(call, ops, "c")
    assert call("rollback")["verified"]


@pytest.mark.parametrize("op", ["copy", "clear"])
def test_a_covered_place_is_refused_before_writing(kick, monkeypatch, op):
    """Even if a plan let one through, no clip may be written over."""
    b, sim, call, index, file = kick
    write(call, [dict(op="clear", track="Thump", bar=1, bars=1)], "a")
    write(
        call,
        [dict(op="hits", track="Thump", bar=1, bars=1, grid="x", path=str(file))],
        "again",
    )
    held = b.scan()
    if op == "copy":
        spec = dict(op="copy", tracks=["Thump"], bar=1, bars=1, to_bar=9)
        plan = composition.plan_copy

        def wrong(*args):
            out, cut = plan(*args)
            out[0]["shifts"] = [4]
            return out, cut

        monkeypatch.setattr(composition, "plan_copy", wrong)
    else:
        spec = dict(op="clear", track="Thump", bar=1, bars=1)

        def wrong(*args):
            args[-1][index + 1] = []
            return index + 1

        monkeypatch.setattr(placing, "spot", wrong)
    r = call(operations=[spec], request_id="b", apply=True)
    assert not r["verified"] and "Verified restored" in r["recovery"], r
    assert b.scan() == held


@pytest.mark.parametrize("insert", ["clone", "group"])
def test_an_untitled_track_may_be_named_in_a_batch_that_inserts_one(
    clone_session, kick, monkeypatch, insert
):
    b, sim, call, index, file = kick
    b.send_command(
        "lom_call", dict(path="live_set", method="create_audio_track", args=[-1])
    )
    track = sim.song.tracks[-1]
    track.name = "9-Audio"
    for t in sim.song.tracks:
        t.is_frozen, t.group_track = False, None
    make, delete = type(track).create_audio_clip, type(track).delete_clip

    def named(self, path, at):
        self.name = "9-Kick"
        return make(self, path, at)

    def unnamed(self, clip):
        delete(self, clip)
        if self is track and not self.arrangement_clips:
            self.name = "9-Audio"

    monkeypatch.setattr(type(track), "create_audio_clip", named)
    monkeypatch.setattr(type(track), "delete_clip", unnamed)
    stamp = b.fingerprint()
    hits = dict(op="hits", track="9-Audio", bar=1, bars=1, grid="x.", path=str(file))
    first = CLONE
    if insert == "group":
        folder = sim.song.tracks[0]
        folder.is_foldable, sim.song.tracks[1].group_track = True, folder
        stamp = b.fingerprint()
        first = dict(PART, group=0)
        place = type(sim.song).create_midi_track

        def inside(self, at=-1):
            made = place(self, at)
            self.tracks[at].group_track = folder
            return made

        monkeypatch.setattr(type(sim.song), "create_midi_track", inside)
    write(call, [first, hits], "b")
    assert call("rollback")["verified"] and b.fingerprint() == stamp
