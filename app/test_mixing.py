# ruff: noqa: F401, F811
"""The mix report, with a simulator that really writes one file per recorder."""

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from MCP_Server import extended_tools, fake_live

import companion as api
import mixing
from test_composition import session

SR = 24000
SECONDS = 6


def tone(hz, level):
    x = level * np.sin(2 * np.pi * hz * np.arange(SR * SECONDS) / SR)
    return np.stack([x, x], 1)


def beats(on):
    """A half second on, a half second off."""
    gate = (np.arange(SR * SECONDS) // (SR // 2)) % 2 == (0 if on else 1)
    return gate[:, None].astype(float)


@pytest.fixture
def studio(session, tmp_path, monkeypatch):
    """Kick, a bass in a group that ducks it, two pads with one name, a muted hat."""
    b, sim, call = session
    song = sim.song
    song.tracks[:] = []
    song.return_tracks[:] = song.return_tracks[:1]
    song.return_tracks[0].name = "A-Room"

    def add(name, parent=None, folder=False, clip=True):
        t = fake_live.FakeTrack(name, midi=False, sends=1)
        t.group_track, t.is_foldable = parent, folder
        t.output_routing_type = fake_live.FakeObj(
            display_name=parent.name if parent else "Main"
        )
        t.input_routing_channel = fake_live.FakeObj(display_name="Post Mixer")
        t.mixer_device.volume.value = 0.85
        for send in t.mixer_device.sends:
            send.is_enabled = True
        song.tracks.append(t)
        if clip and not folder:
            t.arrangement_clips.append(clip_at(0, 64))
        return t

    def clip_at(start, end, file=None):
        return fake_live.FakeObj(
            name="",
            start_time=start,
            end_time=end,
            start_marker=0,
            end_marker=end - start,
            loop_start=0,
            loop_end=end - start,
            looping=False,
            is_midi_clip=False,
            is_audio_clip=True,
            muted=False,
            is_recording=False,
            file_path=str(file or tmp_path / "x.wav"),
        )

    kick = add("Kick")
    group = add("Low", folder=True)
    group.devices.append(
        fake_live.FakeDevice("Ducker", "Ducker", [fake_live.FakeParam("Device On", 1)])
    )
    group.devices[0].is_active = True
    add("Bass", group)
    add("Pad")
    add("Pad")
    add("Hat").mute = True
    add("Later", clip=False)
    sounds = {
        "Kick": tone(50, 0.4) * beats(True),
        "Bass": tone(55, 0.4),
        "Low": tone(55, 0.4) * beats(False),
        "Pad": tone(700, 0.2),
        "Pad 2": tone(5000, 0.004),
        "A-Room": tone(700, 0.01),
    }
    recorded = []
    make = song.create_audio_track

    def create(index=-1):
        made = make(index)
        t = song.tracks[-1]
        t.input_routing_channel = fake_live.FakeObj(display_name="Post Mixer")
        t.available_input_routing_types = [
            fake_live.FakeObj(display_name=n)
            for n in ["Ext. In", "Resampling"]
            + [x.name for x in song.tracks[:7]]
            + ["A-Room"]
        ]
        return made

    start, stop = type(song).start_playing, type(song).stop_playing

    def play(self):
        start(self)
        self.current_song_time = self.start_time + 32

    def halt(self):
        playing = self.is_playing
        stop(self)
        for t in self.tracks:
            if playing and t.arm:
                kind = t.input_routing_type
                at = [k is kind for k in t.available_input_routing_types].index(True)
                name = kind.display_name
                if name == "Resampling":
                    x = sum(sounds[k] for k in ("Kick", "Low", "Pad", "Pad 2"))
                else:
                    x = sounds["Pad 2" if at == 6 else name]
                recorded.append(name if at != 6 else "Pad 2")
                file = tmp_path / f"{t.name} {len(recorded):04}.wav"
                sf.write(file, x, SR, subtype="FLOAT")
                length = SECONDS * self.tempo / 60
                t.arrangement_clips.append(
                    clip_at(self.start_time, self.start_time + length, file)
                )

    monkeypatch.setattr(song, "create_audio_track", create, raising=False)
    object.__setattr__(song, "create_audio_track", create)
    monkeypatch.setattr(type(song), "start_playing", play)
    monkeypatch.setattr(type(song), "stop_playing", halt)
    return b, song, call, recorded, sounds


def row(out, index):
    (found,) = [r for r in out["tracks"] if r[0] == index]
    return dict(zip(out["columns"], found))


def test_reports_every_sounding_track_once(studio):
    b, song, call, recorded, sounds = studio
    before = [t.name for t in song.tracks]
    out = call("mix_report", bar=2, bars=2)
    assert sorted(recorded) == sorted(
        ["Kick", "Low", "Bass", "Pad", "Pad 2", "A-Room", "Resampling"]
    )
    assert [t.name for t in song.tracks] == before
    assert [r[0] for r in out["tracks"]] == [0, 1, 2, 3, 4, "A"]
    assert out["not_heard"] == {"muted": ["Hat"], "no clips here": ["Later"]}
    assert row(out, 1)["state"] == "group" and row(out, 2)["group"] == 1
    assert row(out, 3)["main_band"] == "mids"
    # Same name, different track: the quiet high one is the second.
    assert row(out, 4)["main_band"] == "brilliance"
    assert row(out, 4)["lufs"] < row(out, 3)["lufs"] - 25
    assert out["take"] and out["main"]["integrated_lufs"] > -30
    assert "Pad (3)" in out["bands"]["mids 500-1000"]


def test_a_ducked_bass_does_not_compete_with_the_kick(studio):
    b, song, call, recorded, sounds = studio
    ducked = call("mix_report", bar=2, bars=2)
    assert not [p for p in ducked["compete"] if {"Kick", "Bass"} == set(p[:2])]
    level = row(ducked, 2)["lufs"]
    sounds["Low"] = sounds["Bass"]  # the ducker is off
    loud = call("mix_report", bar=2, bars=2)
    (pair,) = [p for p in loud["compete"] if {"Kick", "Bass"} == set(p[:2])]
    assert pair[2]["sub 20-60"] >= 90
    assert row(loud, 2)["lufs"] > level


def test_covered_tracks_name_what_covers_them(studio):
    b, song, call, recorded, sounds = studio
    sounds["Pad 2"] = tone(720, 0.01)
    out = call("mix_report", bar=2, bars=2)
    assert row(out, 4)["covered_pct"] >= 95 and row(out, 4)["covered_by"] == "Pad (3)"
    assert row(out, 3)["covered_pct"] == 0


def test_solo_and_routing_are_stated(studio):
    b, song, call, recorded, sounds = studio
    song.tracks[2].output_routing_type.display_name = "Main"
    song.tracks[4].output_routing_type.display_name = "Sends Only"
    out = call("mix_report", bar=2, bars=2)
    assert "bypasses its group" in row(out, 2)["state"]
    assert out["not_heard"]["not routed to Main or its group"] == ["Pad (4)"]
    song.tracks[4].output_routing_type.display_name = "Main"
    song.tracks[0].solo = True
    out = call("mix_report", bar=2, bars=2)
    assert "Kick" in out["warning"] and "solo" in row(out, 0)["state"]
    assert set(out["not_heard"]["not soloed"]) == {
        "Bass",
        "Pad (3)",
        "Pad (4)",
        "Later",
    }
    with pytest.raises(ToolError, match="Clear solos"):
        call("mix_report", bar=2, bars=2, compare_bar=6)


def test_two_sections(studio, monkeypatch):
    b, song, call, recorded, sounds = studio
    capture = b.capture_parts

    async def later(bar, bars, parts):
        old = sounds["Pad"]
        if bar == 6:
            sounds["Pad"] = old * 2
        try:
            return await capture(bar, bars, parts)
        finally:
            sounds["Pad"] = old

    monkeypatch.setattr(b, "capture_parts", later)
    out = call("mix_report", bar=2, bars=2, compare_bar=6)["compared"]
    assert out["bars"] == "6-7"
    assert out["moved"][0][0] == "Pad (3)" and out["moved"][0][1] == pytest.approx(
        6, abs=0.2
    )
    assert not out["only_in_first"] and not out["only_in_second"]


def test_many_tracks_take_more_passes(studio, monkeypatch):
    b, song, call, recorded, sounds = studio
    one = call("mix_report", bar=2, bars=2)
    recorded.clear()
    monkeypatch.setattr(mixing, "PASS", 2)
    two = call("mix_report", bar=2, bars=2)
    assert recorded.count("Resampling") == 3 and len(recorded) == 9
    assert two["tracks"] == one["tracks"] and two["compete"] == one["compete"]
    monkeypatch.setattr(mixing, "PASSES", 1)
    with pytest.raises(ToolError, match="The most is 2"):
        call("mix_report", bar=2, bars=2)


def test_a_wrong_input_never_records(studio, monkeypatch):
    b, song, call, recorded, sounds = studio
    monkeypatch.setattr(
        b,
        "route",
        lambda params: params.update(
            value={"$ref": params["value"]["$ref"].rsplit(" ", 1)[0] + " 0"}
        ),
    )
    with pytest.raises(ToolError, match="No owned transport"):
        call("mix_report", bar=2, bars=2)
    assert not recorded and len(song.tracks) == 7


def test_a_clip_open_on_another_track_survives(studio, monkeypatch):
    b, song, call, recorded, sounds = studio
    view = type(song.view)
    old = view.__setattr__
    clip = song.tracks[3].arrangement_clips[0]

    def place(self, name, value):
        old(self, name, value)
        if name == "detail_clip" and value is not None:  # as Live 12.4 does
            old(self, "selected_track", song.tracks[3])

    song.view.detail_clip = clip
    song.view.selected_track = song.tracks[0]
    monkeypatch.setattr(view, "__setattr__", place)
    delete = song.delete_track

    def gone(index):
        delete(index)
        old(song.view, "detail_clip", None)

    object.__setattr__(song, "delete_track", gone)
    assert call("mix_report", bar=2, bars=2)["tracks"]
    assert song.view.detail_clip is clip and song.view.selected_track is song.tracks[0]
