# ruff: noqa: F401, F811
"""Swapping a clone's instrument and comparing several sounds on one part."""

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from MCP_Server import fake_live

import companion as api
import handover
import sounds
from test_agent_workflow import enabled, write
from test_composition import PART, clone_session, session
from test_handover import activators

SR = 48000
LEVEL = dict(Operator=0.05, Drift=0.2, Meld=0.0125, Tension=0.0)


@pytest.fixture
def lead(clone_session, monkeypatch):
    b, sim, call = clone_session
    monkeypatch.setattr(handover, "triggers", lambda path: {})
    for name in ("Meld", "Tension"):
        monkeypatch.setitem(
            fake_live.INSERTABLE,
            name,
            lambda name=name: fake_live.FakeDevice(
                name, name, [fake_live.FakeParam("Device On", 1)]
            ),
        )
    insert = fake_live._insert_device

    def placed(devices, name, index=-1):
        # Live puts an instrument before the effects wherever it is dropped.
        device = insert(devices, name, index)
        if name in fake_live.INSTRUMENTS:
            devices.remove(device)
            devices.insert(0, device)
        return device

    monkeypatch.setattr(fake_live, "_insert_device", placed)
    monkeypatch.setattr(
        fake_live.FakeDevice,
        "type",
        property(lambda d: 1 if d.name in fake_live.INSTRUMENTS else 2),
        raising=False,
    )
    made = write(call, [PART, dict(op="effect", track="lead", effect="Reverb")], "lead")
    index = made["aliases"]["lead"]
    activators(sim)
    sim.song.tracks[index].group_track = None
    for send in sim.song.tracks[index].mixer_device.sends:
        send.is_enabled = True
    log = []

    async def capture(bar, bars, pre=1, tail=0, **kw):
        solo = [t for t in sim.song.tracks if t.solo]
        on = solo or [
            t for t in sim.song.tracks if t.name.startswith(("try", "First", "lead"))
        ]
        playing = [t for t in on if t.mixer_device.track_activator.value and t.devices]
        log.append((bool(solo), [t.devices[0].name for t in playing]))
        folder = b.folder / f"take{len(log)}" / "audio"
        folder.mkdir(parents=True)
        t = playing[0]
        db = sounds.units.parse(
            t.mixer_device.volume.str_for_value(t.mixer_device.volume.value)
        )[0]
        x = (
            LEVEL[t.devices[0].name]
            * 10 ** (db / 20)
            * np.sin(np.arange(SR * 2) * 0.06)
        )
        sf.write(folder / "range.wav", np.stack([x, x], 1), SR, subtype="FLOAT")
        return dict(directory=str(folder), report={})

    monkeypatch.setattr(b, "capture", capture)
    monkeypatch.setattr(sounds.retention, "discard", lambda b, takes: None)

    def tool(**kw):
        out = asyncio.run(
            api.app.call_tool("compare_sounds", dict(session="x", **kw))
        ).content
        return json.loads(out[0].text), out[1:]

    return b, sim, call, index, tool, log


def test_swap_needs_a_fresh_clone(lead):
    b, sim, call, index, tool, log = lead
    swap = dict(op="swap", track="c", sound=dict(name="Drift"))
    clone = dict(
        op="clone",
        track=index,
        alias="c",
        name="Copy",
        clips="all",
        automation="preserve",
    )
    with pytest.raises(ToolError, match="other"):
        call(operations=[dict(swap, track="other")], request_id="a")
    with pytest.raises(ToolError, match="stock instrument"):
        call(operations=[clone, dict(swap, sound=dict(name="Moog"))], request_id="b")
    stamp = b.fingerprint()
    r = write(
        call,
        [
            clone,
            swap,
            dict(
                op="controls",
                track="c",
                device=0,
                parameters=[dict(name="Filter Freq", value=0.25)],
            ),
        ],
        "c",
    )
    t = sim.song.tracks[r["aliases"]["c"]]
    assert [d.name for d in t.devices] == ["Drift", "Reverb"] and t.name == "Copy"
    assert len(t.arrangement_clips) == 1
    assert call("rollback")["verified"] and b.fingerprint() == stamp


def test_compare_matches_loudness_and_restores(lead):
    b, sim, call, index, tool, log = lead
    stamp = b.fingerprint()
    result, audio = tool(
        track=index,
        bar=1,
        bars=2,
        options=[dict(name="Drift"), dict(name="Meld"), dict(name="Tension")],
    )
    assert b.fingerprint() == stamp and len(audio) >= 4
    a, louder, quieter, silent = result["options"]
    assert [o["option"] for o in result["options"]] == list("ABCD")
    drop = sounds.level(b, sim_id(b, index))[2]
    assert louder["fader_db"] == pytest.approx(drop - 12, abs=0.3)
    assert quieter["unmatched_db"] > 0 or quieter["fader_db"] == pytest.approx(
        drop + 12, abs=0.3
    )
    assert "Silent" in silent["note"] and "fader_db" not in silent
    # One track plays at a time: first alone, then in the mix.
    assert [names for _, names in log] == [
        [n]
        for n in (
            "Operator",
            "Operator",
            "Drift",
            "Drift",
            "Meld",
            "Meld",
            "Tension",
            "Tension",
        )
    ]
    assert [solo for solo, _ in log] == [True, False] * 4


def sim_id(b, index):
    return b.get("live_set tracks", "name")[index]["$id"]


def test_keep_puts_one_in_place_and_rolls_back(lead):
    b, sim, call, index, tool, log = lead
    result, _ = tool(track=index, options=[dict(name="Drift")])
    stamp = b.fingerprint()
    name = sim.song.tracks[index].name
    with pytest.raises(ToolError, match="Choose A or B"):
        tool(ticket=result["ticket"], keep="C")
    assert tool(ticket=result["ticket"], keep="A")[0]["changed"] is False
    kept, _ = tool(ticket=result["ticket"], keep="B")
    old, new = sim.song.tracks[index : index + 2]
    assert old.name == "(old) " + name and old.mixer_device.track_activator.value == 0
    assert new.name == name and new.devices[0].name == "Drift"
    assert sounds.level(b, sim_id(b, index + 1))[2] == pytest.approx(
        result["options"][1]["fader_db"], abs=0.1
    )
    assert call("rollback")["verified"] and b.fingerprint() == stamp


def test_keep_again_after_rolling_back(lead):
    b, sim, call, index, tool, log = lead
    result, _ = tool(track=index, options=[dict(name="Drift"), dict(name="Meld")])
    stamp, count = b.fingerprint(), len(sim.song.tracks)
    for keep, name in ("B", "Drift"), ("C", "Meld"), ("B", "Drift"), ("B", "Drift"):
        kept, _ = tool(ticket=result["ticket"], keep=keep)
        assert sim.song.tracks[index + 1].devices[0].name == name
        # The same call twice, as after a timeout, must not add a second track.
        assert tool(ticket=result["ticket"], keep=keep)[0]["ticket"] == kept["ticket"]
        assert len(sim.song.tracks) == count + 1
        assert call("rollback")["verified"] and b.fingerprint() == stamp


def test_keep_again_after_a_failure(lead, monkeypatch):
    b, sim, call, index, tool, log = lead
    result, _ = tool(track=index, options=[dict(name="Drift")])
    stamp, send, failed = b.fingerprint(), b.send_command, []

    def once(kind, params, **kw):
        if "duplicate_track" in str(params) and not failed:
            failed.append(1)
            raise ConnectionError("one hiccup")
        return send(kind, params, **kw)

    monkeypatch.setattr(b, "send_command", once)
    with pytest.raises(ToolError, match="one hiccup"):
        tool(ticket=result["ticket"], keep="B")
    assert b.fingerprint() == stamp
    assert tool(ticket=result["ticket"], keep="B")[0]["verified"]
    assert sim.song.tracks[index + 1].devices[0].name == "Drift"


def test_failed_recording_restores_the_set(lead, monkeypatch):
    b, sim, call, index, tool, log = lead
    stamp = b.fingerprint()

    async def broken(*a, **k):
        raise RuntimeError("driver stopped")

    monkeypatch.setattr(b, "capture", broken)
    with pytest.raises(Exception):
        tool(track=index, options=[dict(name="Drift")])
    assert b.fingerprint() == stamp and not any(t.solo for t in sim.song.tracks)


def test_compare_says_what_is_missing(lead):
    b, sim, call, index, tool, log = lead
    for kw, message in (
        (dict(track=index, bar=30, options=[dict(name="Drift")]), "Write the notes"),
        (dict(track=index), "1-3 options"),
        (dict(track=index, options=[dict(name="x", source="live")]), "preset_search"),
        (dict(ticket="0" * 32, keep="B"), "No sound comparison"),
    ):
        with pytest.raises(ToolError, match=message):
            tool(**kw)
    assert not log


def test_failed_swap_rolls_back(lead):
    b, sim, call, index, tool, log = lead
    stamp = b.fingerprint()
    clone = dict(
        op="clone",
        track=index,
        alias="c",
        name="Copy",
        clips="all",
        automation="preserve",
    )
    swap = dict(op="swap", track="c", sound=dict(name="Collision"))
    r = call(operations=[clone, swap], request_id="x", apply=True)
    assert not r["verified"] and "Verified restored" in r["recovery"], r
    assert b.fingerprint() == stamp
