# ruff: noqa: F401, F811
"""Rolling back the right edit, with any view open, and after Live stops answering."""

import uuid

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from MCP_Server import connection, fake_live

import bridge
import companion as api
import cycle
import efficient
from test_agent_workflow import enabled, write
from test_composition import PART, session
from test_mixing import studio


@pytest.fixture
def note(session, monkeypatch):
    """One part with a note to mute. Recording is a stand-in that can fail."""
    b, sim, call = session
    track = write(call, [PART], "part")["aliases"]["lead"]
    ident = b.notes(track, 0)["notes"][0]["note_id"]
    broken = []

    async def capture(*args, **kw):
        if broken and not broken.pop(0):
            raise RuntimeError("no recording")
        folder = b.folder / uuid.uuid4().hex / "audio"
        folder.mkdir(parents=True)
        return dict(directory=str(folder), report={})

    monkeypatch.setattr(b, "capture", capture)
    monkeypatch.setattr(cycle, "compare", lambda *a, **k: {})
    monkeypatch.setattr(efficient, "offer", lambda *a, **k: None)

    def mute():
        return call(
            "try_mute",
            track=track,
            clip=0,
            note_id=ident,
            bar=1,
            bars=1,
            intent="x",
            detail=True,
        )["ticket"]

    def muted():
        return b.notes(track, 0)["notes"][0]["mute"]

    return b, sim, call, mute, muted, broken


@pytest.mark.parametrize("how", ["revert", "keep", "rollback", "failed take"])
def test_rollback_never_repeats_a_mute(note, how):
    b, sim, call, mute, muted, broken = note
    count = len(sim.song.tracks)
    if how == "failed take":
        broken[:] = [True, False]
        with pytest.raises(ToolError):
            mute()
    else:
        ticket = mute()
        assert muted()
        if how != "rollback":
            call("decision", ticket=ticket, choice=how, heard="h", confidence="low")
        if how != "revert":
            call("rollback")
    assert not muted()
    # The next one back is the part itself, not the mute that is already undone.
    assert call("rollback")["verified"] and len(sim.song.tracks) == count - 1
    with pytest.raises(ToolError, match="No change left"):
        call("rollback")


def test_a_mute_restored_by_its_undo_ticket_is_the_latest_change(note):
    b, sim, call, mute, muted, broken = note
    ticket = mute()
    call("decision", ticket=ticket, choice="keep", heard="h", confidence="low")
    call("rollback", ticket=call("rollback")["inverse"])
    assert muted()
    call("rollback")
    assert not muted()


@pytest.fixture
def view(session, monkeypatch):
    """Live's view as LISTENING.md records it. None cannot close Detail View."""
    b, sim, call = session
    song, kind = sim.song, fake_live.FakeSongView
    old = kind.__setattr__
    old(song.view, "detail_clip", None)

    def place(self, name, value):
        if name == "detail_clip":
            if value is None:
                raise RuntimeError("Live rejects None")
            old(self, name, value)
            for t in song.tracks:
                if any(value is c for c in t.arrangement_clips):
                    old(self, "selected_track", t)
            return
        if name == "selected_track" and value is not self.selected_track:
            old(self, "detail_clip", None)
        old(self, name, value)

    monkeypatch.setattr(kind, "__setattr__", place)
    return song.view


@pytest.mark.parametrize("mode", ["compose", "mix"])
@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("op", ["effect", "set"])
def test_rollback_with_a_clip_open(session, view, monkeypatch, mode, selected, op):
    b, sim, call = session
    track = write(call, [PART], "part")["aliases"]["lead"]
    song = sim.song
    view.selected_track = song.tracks[track if selected else 0]
    stamp = b.fingerprint()

    async def capture(*args, **kw):
        return dict(directory="x", report={})

    monkeypatch.setattr(b, "capture", capture)
    monkeypatch.setattr("composition.compare", lambda *a, **k: {})
    monkeypatch.setattr(efficient, "compact", lambda pair: {})
    monkeypatch.setattr(api.retention, "rotate", lambda *a, **k: {})
    change = dict(
        effect=dict(op="effect", track=track, effect="Reverb"),
        set=dict(op="set", track=track, field="volume", value=0.5),
    )[op]
    kw = dict(mode="mix", bar=1, bars=1) if mode == "mix" else {}
    ticket = call(operations=[change], request_id="x", apply=True, **kw)["ticket"]
    before = b.state()["view"]
    view.detail_clip = song.tracks[track].arrangement_clips[0]
    if mode == "mix":
        call("decision", ticket=ticket, choice="revert", heard="h", confidence="low")
    else:
        assert call("rollback", ticket=ticket)["verified"]
    assert b.fingerprint(expected_view=before) == stamp
    assert (
        not api.pending(b)
        and view.selected_track is song.tracks[track if selected else 0]
    )
    # Nothing is left in the way of the next edit or of going back further.
    write(call, [dict(op="set", track=track, field="volume", value=0.6)], "next")
    assert call("rollback")["verified"] and call("rollback")["verified"]


@pytest.fixture
def stall(studio, monkeypatch):
    """Live stops answering once the take plays, for this many requests."""
    b, song, call, recorded, sounds = studio
    left = []
    exchange = b.client._exchange

    def answer(kind, params, timeout):
        if left and (song.is_playing or left[0] != left[1]):
            left[1] -= 1
            if left[1] < 0:
                left.clear()
            else:
                raise TimeoutError("timed out")
        return exchange(kind, params, timeout)

    monkeypatch.setattr(b.client, "_exchange", answer)
    monkeypatch.setattr(bridge, "RETRY_S", 0.01)
    song.tracks[0].arm = True
    return b, song, call, lambda n: left.extend((n, n))


@pytest.mark.parametrize("requests", [1, 2, 6])
def test_a_stall_during_a_take_stops_live_and_cleans_up(stall, requests):
    b, song, call, start = stall
    names = [t.name for t in song.tracks]
    start(requests)
    with pytest.raises(ToolError, match="Timeout waiting"):
        call("mix_report", bar=2, bars=2)
    assert not song.is_playing and not song.record_mode
    assert [t.name for t in song.tracks] == names
    assert [t.arm for t in song.tracks] == [True] + [False] * 6
    assert call("mix_report", bar=2, bars=2)["tracks"]


@pytest.mark.parametrize("cause", ["too long", "restarted"])
def test_recorders_stay_until_live_has_stopped(stall, monkeypatch, cause):
    b, song, call, start = stall
    count = len(song.tracks)
    if cause == "too long":
        # Live wakes just after the stop gave up, so cleaning up would now work.
        monkeypatch.setattr(bridge, "STOP_S", 0)
        start(2)
    else:
        start(1)
        token, greet = connection.session_token, b.client._greet

        def another_launch():
            monkeypatch.setattr(connection, "session_token", token)
            greet()
            monkeypatch.setattr(connection, "session_token", lambda: "another launch")

        monkeypatch.setattr(b.client, "_greet", another_launch)
    with pytest.raises(ToolError, match="may still be recording"):
        call("mix_report", bar=2, bars=2)
    # Deleting them, or arming Kick again, would let the take run over the song.
    assert song.is_playing and song.record_mode
    assert len(song.tracks) > count and not song.tracks[0].arm
