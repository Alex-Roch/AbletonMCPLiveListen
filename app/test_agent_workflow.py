# ruff: noqa: F401, F811
"""Held plans, section copies, shorthand notes, names, display values and measuring."""

import asyncio
import json
import shutil
import subprocess
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError
from MCP_Server import fake_live

import companion as api
import arrange
import composition
import efficient
import envelopes
import retention
import styling
import track_ops
import units
from bridge import Bridge, changes
from test_composition import MORE, PART, session


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    # The upstream fake omits is_enabled on mixer and device parameters.
    monkeypatch.setattr(fake_live.FakeParam, "is_enabled", True, raising=False)


def clips(b, track):
    return b.get(
        f"live_set tracks {track} arrangement_clips", "name start_time end_time"
    )


def spans(b, track):
    return [(c["start_time"], c["end_time"]) for c in clips(b, track)]


def write(call, ops, name="w"):
    result = call(operations=ops, request_id=name, apply=True)
    assert result["verified"], result
    return result


def test_apply_from_held_plan(session):
    b, _, call = session
    plan = call()
    with pytest.raises(ToolError, match="Stale"):
        call(operations=None, revision="0" * 64)
    result = call(operations=None, intent="", revision=plan["revision"])
    assert result["verified"] and len(clips(b, result["aliases"]["lead"])) == 3
    assert call(operations=None, revision=plan["revision"])["replayed"]
    with pytest.raises(ToolError, match="Resend operations"):
        call(operations=None, request_id="unknown", revision="x")


def test_held_plan_goes_stale(session):
    b, sim, call = session
    plan = call()
    sim.song.tracks[0].name = "Other musician"
    with pytest.raises(ToolError, match="Stale"):
        call(operations=None, revision=plan["revision"])
    assert not list(b.folder.iterdir())


def test_apply_in_one_call_still_checks_first(session):
    b, _, call = session
    stamp = b.fingerprint()
    with pytest.raises(ToolError, match="Operation 2"):
        call(operations=[PART, dict(MORE, bar=2)], apply=True)
    assert b.fingerprint() == stamp and not list(b.folder.iterdir())
    result = call(apply=True)
    assert result["verified"]
    assert call("rollback")["verified"] and b.fingerprint() == stamp
    with pytest.raises(ToolError, match="No change left"):
        call("rollback")


def test_batch_scans_do_not_grow_with_steps(session, monkeypatch):
    b, _, call = session
    scans = []
    scan = Bridge.scan
    monkeypatch.setattr(
        Bridge, "scan", lambda self, **kw: scans.append(1) or scan(self, **kw)
    )
    counts = []
    for n, repeat in enumerate((1, 12)):
        scans.clear()
        write(call, [dict(PART, bars=1, notes=[[60, 0, 1, 80]], repeat=repeat)], str(n))
        counts.append(len(scans))
    assert counts[0] == counts[1] <= 3


def test_foreign_change_during_batch_is_not_absorbed(session, monkeypatch):
    b, sim, call = session
    commit = composition.commit_step

    def meddled(b, step):
        out = commit(b, step)
        sim.song.tracks[1].mixer_device.volume.value = 0.11
        return out

    monkeypatch.setattr(composition, "commit_step", meddled)
    result = call(apply=True)
    assert not result["verified"] and "uncertain" in result["recovery"]
    assert sim.song.tracks[1].mixer_device.volume.value == 0.11


def test_chords_and_grid(session):
    b, _, call = session
    ops = [
        dict(PART, notes=[[[57, 60, 64], 0, 4, 80], [72, 4, 1, 90]]),
        dict(
            op="part",
            track="lead",
            name="Beat",
            bar=5,
            bars=2,
            grid={"36": "x... o... X... ....", "42": "x."},
        ),
    ]
    r = write(call, ops)
    track = r["aliases"]["lead"]
    assert sorted(n["pitch"] for n in b.notes(track, 0)["notes"]) == [57, 60, 64, 72]
    beat = b.notes(track, 1)["notes"]
    kicks = [(n["start_time"], n["velocity"]) for n in beat if n["pitch"] == 36]
    assert sorted(kicks) == [(0, 90), (1, 55), (2, 115), (4, 90), (5, 55), (6, 115)]
    assert sum(n["pitch"] == 42 for n in beat) == 16


@pytest.mark.parametrize(
    "grid", [{"kick": "x"}, {"128": "x"}, {"36": "x?"}, {"36": "...."}]
)
def test_bad_grid(session, grid):
    _, _, call = session
    with pytest.raises(ToolError, match="[Gg]rid"):
        call(operations=[dict(PART, notes=[], grid=grid)])


def test_copy_section_round_trip(session):
    b, sim, call = session
    lead = write(call, [PART, dict(MORE, repeat=1)], "a")["aliases"]["lead"]
    audio = fake_live._new_audio_clip("/tmp/loop.wav")
    for k, v in dict(is_arrangement_clip=True, start_time=0.0, end_time=8.0).items():
        object.__setattr__(audio, k, v)
    sim.song.tracks[2].arrangement_clips.append(audio)
    stamp = b.fingerprint()
    op = dict(op="copy", bar=1, bars=4, to_bar=5, times=2)
    plan = call(operations=[op], request_id="c")
    assert plan["plan"][0]["clips"] == 6 and plan["plan"][0]["bars"] == [5, 12]
    r = call(operations=None, request_id="c", revision=plan["revision"])
    assert r["verified"], r
    assert spans(b, lead) == [(0, 8), (8, 12), (16, 24), (24, 28), (32, 40), (40, 44)]
    assert spans(b, 2) == [(0, 8), (16, 24), (32, 40)]
    first, copied = (b.notes(lead, i)["notes"] for i in (0, 2))
    assert [(n["pitch"], n["start_time"]) for n in first] == [
        (n["pitch"], n["start_time"]) for n in copied
    ]
    assert call("rollback", ticket=r["ticket"])["verified"] and b.fingerprint() == stamp


def unwarped_clip(**values):
    return dict(
        dict(
            name="Glass",
            start_time=4.0,
            end_time=5.0,
            loop_start=0.00799996878121878,
            loop_end=0.60799996878121877,
            start_marker=0.00799996878121878,
            end_marker=0.7133332813020313,
            looping=False,
            content=dict(warping=False, gain=0.5, pitch_coarse=0, pitch_fine=0),
        ),
        **values,
    )


def test_unwarped_copies_allow_rounding_only():
    """Live 12.4.16 moved the loop end of an unwarped copy by 1e-7 s."""
    clip = unwarped_clip()
    noise = 0.60799986378787125
    assert not arrange.differences(clip, dict(clip, loop_end=noise), 90)
    quiet = dict(clip, content=dict(clip["content"], gain=0.4))
    assert arrange.differences(clip, quiet, 90) == [
        "Glass > content > gain: 0.5 to 0.4"
    ]
    warped = dict(clip, content=dict(warping=True, gain=0.5))
    assert arrange.differences(warped, dict(warped, loop_end=noise), 90)


def test_unheard_end_may_be_trimmed():
    """One beat at 120 BPM is heard for 0.5 s. Live trims a longer stored end."""
    clip = unwarped_clip()
    heard = clip["loop_start"] + 0.5
    assert not arrange.differences(clip, dict(clip, loop_end=heard), 120)
    assert arrange.differences(clip, dict(clip, loop_end=heard - 0.001), 120)
    assert arrange.differences(clip, dict(clip, start_marker=0.0), 120)
    low = dict(clip, content=dict(warping=False, pitch_coarse=-12, pitch_fine=0))
    half = clip["loop_start"] + 0.25
    assert not arrange.differences(low, dict(low, loop_end=half), 120)
    assert arrange.differences(low, dict(low, loop_end=half - 0.001), 120)
    looped = dict(clip, looping=True)
    assert arrange.differences(looped, dict(looped, loop_end=heard), 120)


def test_neighbour_noise_on_unwarped_audio(session, monkeypatch):
    """Live 12.4.16 moved a touching unwarped clip's end by one float step."""
    b, sim, call = session
    audio = fake_live._new_audio_clip("/tmp/loop.wav")
    end = 3.6363636363636362
    values = dict(is_arrangement_clip=True, start_time=0.0, end_time=8.0)
    for k, v in dict(values, warping=False, loop_end=end).items():
        object.__setattr__(audio, k, v)
    sim.song.tracks[2].arrangement_clips.append(audio)
    stamp = b.fingerprint()
    raw = b.client.send_command

    def nudged(kind, params=None, *a, **k):
        out = raw(kind, params, *a, **k)
        if "duplicate_clip_to_arrangement" in str(params):
            object.__setattr__(audio, "loop_end", 3.6363636363636367)
        return out

    monkeypatch.setattr(b.client, "send_command", nudged)
    op = dict(op="copy", bar=1, bars=2, to_bar=3, times=3, tracks=[2])
    r = call(operations=[op], apply=True)
    assert r["verified"], r
    assert audio.loop_end != end
    assert call("rollback", ticket=r["ticket"])["verified"] and b.fingerprint() == stamp


def test_copy_refusals(session):
    b, _, call = session
    write(call, [PART, dict(MORE, repeat=1)], "a")
    stamp = b.fingerprint()
    for op, message in [
        (dict(bar=2, bars=2, to_bar=9), "1 clips cross the section edge.*crossing="),
        (dict(bar=1, bars=2, to_bar=3), "already has a clip"),
        (dict(bar=1, bars=2, to_bar=2), "already has a clip"),
        (dict(bar=20, bars=2, to_bar=30), "No clips"),
        (dict(bar=1, bars=2, to_bar=9, tracks=["Nope"]), "No track named"),
    ]:
        with pytest.raises(ToolError, match=message):
            call(operations=[dict(op, op="copy")], request_id="b")
    assert b.fingerprint() == stamp


def test_failed_copy_leaves_nothing(session, monkeypatch):
    b, _, call = session
    write(call, [PART], "a")
    stamp = b.fingerprint()
    monkeypatch.setattr(composition.arrange, "shape", lambda clip: clip["$id"])
    r = call(
        operations=[dict(op="copy", bar=1, bars=2, to_bar=5)],
        request_id="b",
        apply=True,
    )
    assert not r["verified"] and "Verified restored" in r["recovery"]
    assert b.fingerprint() == stamp


def test_changed_copy_blocks_rollback(session):
    b, sim, call = session
    lead = write(call, [PART], "a")["aliases"]["lead"]
    r = write(call, [dict(op="copy", bar=1, bars=2, to_bar=5)], "b")
    sim.song.tracks[lead].arrangement_clips[1].name = "Human"
    with pytest.raises(ToolError, match="changed"):
        call("rollback", ticket=r["ticket"])
    assert len(clips(b, lead)) == 2


def test_names_and_display_values(session):
    b, sim, call = session
    name = sim.song.tracks[1].name
    stamp = b.fingerprint()
    r = write(
        call,
        [
            dict(op="set", track=name.upper(), field="volume", value="-6 dB"),
            dict(op="set", track=name, field="name", value="Bass two"),
        ],
    )
    fader = sim.song.tracks[1].mixer_device.volume
    assert fader.str_for_value(fader.value) == "-6.0 dB"
    assert call("rollback", ticket=r["ticket"])["verified"] and b.fingerprint() == stamp
    with pytest.raises(ToolError, match="Closest"):
        call(operations=[dict(op="set", track=name + "x", field="pan", value=0.1)])
    with pytest.raises(ToolError, match="takes raw|out of range"):
        call(operations=[dict(op="set", track=name, field="volume", value="40 dB")])


@pytest.mark.parametrize("track", [None, "lead"])
def test_index_and_name_must_agree(session, track):
    """The new track is only checked once it exists, while the batch writes."""
    b, sim, call = session
    lead = write(call, [PART], "part")["aliases"]["lead"]
    rows = b.get(f"live_set tracks {lead} devices 0 parameters", "name value")
    at = [r["name"] for r in rows].index("Volume")
    stamp = b.fingerprint()

    def ops(name):
        p = dict(index=at, name=name, display="-20 dB")
        change = dict(op="controls", device=0, parameters=[p])
        if track:
            return [dict(PART, bar=9), dict(change, track=track)]
        return [dict(change, track=lead)]

    wrong = "is 'Volume', not 'Filter Freq'"
    if track:
        r = call(operations=ops("Filter Freq"), request_id="bad", apply=True)
        assert wrong in r["error"] and "Verified restored" in r["recovery"], r
    else:
        with pytest.raises(ToolError, match=wrong):
            call(operations=ops("Filter Freq"), request_id="bad", apply=True)
    assert b.fingerprint() == stamp
    write(call, ops("Volume"), "good")


def test_display_search_reads_only():
    sent = []

    def reply(kind, params):
        sent.extend(c["params"]["method"] for c in params["commands"])

        def text(v):
            hz = 20 * 1000**v
            return f"{hz / 1000:.2f} kHz" if hz >= 1000 else f"{hz:.0f} Hz"

        return dict(
            results=[
                dict(status="success", result=dict(result=text(c["params"]["args"][0])))
                for c in params["commands"]
            ]
        )

    b = type("B", (), {"client": type("C", (), {"send_command": staticmethod(reply)})})
    info = dict(name="Frequency", min=0, max=1, is_quantized=False)
    raw = units.resolve(b, "id 1", info, "800 Hz")
    assert abs(20 * 1000**raw - 800) < 1
    assert abs(20 * 1000 ** units.resolve(b, "id 1", info, "2.5 kHz") - 2500) < 10
    for bad in ("-6 dB", "800", "loud", "30 kHz"):
        with pytest.raises(RuntimeError, match="shows"):
            units.resolve(b, "id 1", info, bad)
    assert set(sent) == {"str_for_value"}


def test_compressor_ratio_as_shown():
    def text(v):
        return "inf : 1" if v >= 1 else f"{1 / (1 - v):.2f} : 1"

    def reply(kind, params):
        return dict(
            results=[
                dict(status="success", result=dict(result=text(c["params"]["args"][0])))
                for c in params["commands"]
            ]
        )

    b = type("B", (), {"client": type("C", (), {"send_command": staticmethod(reply)})})
    info = dict(name="Ratio", min=0, max=1, is_quantized=False)
    for wanted, raw in (("4:1", 0.75), ("2.00 : 1", 0.5), ("8", 0.875), ("inf : 1", 1)):
        assert abs(units.resolve(b, "id 1", info, wanted) - raw) < 0.002
    with pytest.raises(RuntimeError, match="out of range"):
        units.resolve(b, "id 1", info, "0.5:1")


def test_unmarked_plugin_switch():
    def reply(kind, params):
        return dict(
            results=[
                dict(
                    status="success",
                    result=dict(
                        result="On" if c["params"]["args"][0] >= 0.5 else "Off"
                    ),
                )
                for c in params["commands"]
            ]
        )

    b = type("B", (), {"client": type("C", (), {"send_command": staticmethod(reply)})})
    info = dict(name="Clip", min=0, max=1, is_quantized=False)
    assert units.resolve(b, "id 1", info, "on") == 1
    assert units.resolve(b, "id 1", info, "Off") == 0
    with pytest.raises(RuntimeError, match="Clip shows Off to On"):
        units.resolve(b, "id 1", info, "Half")


def test_session_defaults_to_open_copy(monkeypatch):
    seen = []

    async def token():
        return "a" * 32

    async def pages(folder, *args):
        return {}

    monkeypatch.setattr(api.app, "open_session", token)
    monkeypatch.setattr(api, "live", lambda: type("B", (), {"folder": None})())
    monkeypatch.setattr(api, "bind", lambda b, session: seen.append(session) or b)
    monkeypatch.setattr(efficient, "recap", lambda *a: {})
    asyncio.run(api.app.call_tool("project_recap", {}))
    asyncio.run(api.app.call_tool("project_recap", {"session": "b" * 32}))
    assert seen == ["a" * 32, "b" * 32]
    tools = {t.name: t.input_schema for t in asyncio.run(api.app.list_tools())}
    assert "session" not in tools["project_recap"].get("required", [])
    assert "session" not in tools["try_midi"]["required"]


def test_measure(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    token, ticket = uuid.uuid4().hex, uuid.uuid4().hex
    root = tmp_path / token / "evidence"
    t = np.arange(48000 * 4) / 48000
    record = dict(ticket=ticket)
    takes = []
    for k, gain in (("a", 0.1), ("b", 0.2)):
        takes.append(uuid.uuid4().hex)
        folder = root / takes[-1] / "audio"
        folder.mkdir(parents=True)
        (folder / "quality.json").write_text("{}")
        tone = gain * np.sin(2 * np.pi * 997 * t)
        sf.write(folder / "range.wav", np.column_stack([tone, tone]), 48000, "FLOAT")
        record[k] = dict(directory=str(folder))
    (root / (ticket + "-pair.json")).write_text(json.dumps(record))

    def call(**kw):
        return json.loads(
            asyncio.run(api.app.call_tool("measure", dict(session=token, **kw)))
            .content[0]
            .text
        )

    one = call(take=takes[0])
    # BS.1770: a stereo 997 Hz sine at -20 dBFS peak reads -20 LUFS.
    assert abs(one["integrated_lufs"] + 20) < 0.2
    assert max(one["band_energy_percent"], key=one["band_energy_percent"].get) == "mid"
    assert abs(call(ticket=ticket)["b_minus_a"]["integrated_lufs"] - 6.02) < 0.05
    louder = str(root / takes[1] / "audio" / "range.wav")
    assert call(take=takes[0], reference=louder)["reference"]["observations"]
    with pytest.raises(ToolError):
        call()


def heavy(sim, tracks=30, controls=200):
    """More plug-in parameters than Live's script can remember IDs for."""
    for i in range(tracks):
        sim.song.create_midi_track(-1)
        track = sim.song.tracks[-1]
        track.name = f"Heavy {i}"
        track.insert_device("Operator")
        device = track.devices[0]
        device.parameters = list(device.parameters) + [
            fake_live.FakeParam(f"Macro {k}", 0.5) for k in range(controls)
        ]
        track.create_midi_clip(0, 16)


def test_plugin_heavy_set_is_editable(session):
    b, sim, call = session
    heavy(sim)
    count = sum(len(d.parameters) for t in sim.song.tracks for d in t.devices)
    assert count > 4096
    stamp = b.fingerprint()
    volume = dict(op="set", track="Heavy 2", field="volume", value=0.5)
    write(call, [volume, PART])
    assert b.fingerprint() != stamp
    assert call("rollback")["verified"] and b.fingerprint() == stamp
    # The parameters still count, even though they carry no IDs.
    sim.song.tracks[-1].devices[0].parameters[-1].value = 0.6
    assert b.fingerprint() != stamp


def test_many_session_slots_do_not_crowd_out_media_checks(session):
    b, sim, _ = session
    heavy(sim, tracks=24, controls=0)
    for track in sim.song.tracks:
        slots = list(track.clip_slots)
        track.take_lanes = []
        track.clip_slots = slots + [type(slots[0])() for _ in range(200)]
    assert sum(len(t.clip_slots) for t in sim.song.tracks) > 4096
    assert isinstance(retention.references(b), set)


def test_refused_read_names_the_path_and_reason(session):
    b, _, _ = session
    with pytest.raises(RuntimeError, match=r"id 99 devices: Unknown id 99"):
        b.read_many([("live_set", "tempo"), ("id 99 devices", "name")] * 2)


def test_tempo_wording(session):
    _, _, call = session
    with pytest.raises(ToolError, match="whole song. Leave out track"):
        call(operations=[dict(op="set", track=0, field="tempo", value=160)])
    with pytest.raises(ToolError, match="Give the track whose volume"):
        call(operations=[dict(op="set", field="volume", value=0.5)])


@pytest.mark.parametrize("cause", [ConnectionRefusedError("x"), TimeoutError()])
def test_lost_connection_says_what_to_do(monkeypatch, cause):
    def gone():
        raise cause

    monkeypatch.setattr(api, "live", gone)
    with pytest.raises(ToolError, match="Live stopped answering.*check pending"):
        asyncio.run(api.app.call_tool("remix_status", {}))


def test_other_crashes_stay_private(monkeypatch):
    def broken():
        raise KeyError("internal detail")

    monkeypatch.setattr(api, "live", broken)
    with pytest.raises(ToolError) as caught:
        asyncio.run(api.app.call_tool("remix_status", {}))
    assert "internal detail" not in str(caught.value)
    assert "stopped answering" not in str(caught.value)


def test_modulated_control_does_not_block_editing(session, monkeypatch):
    """A Max LFO moves its target while Live is stopped. Live disables that target."""
    b, sim, call = session
    device = sim.song.tracks[0].devices[0]
    driven = fake_live.FakeParam("Chain Selector", 0.0, 0, 127)
    driven.is_enabled = False
    device.parameters = [*device.parameters, driven]
    inner = b.client.send_command

    def wobble(*args, **kwargs):
        driven.value = 89.0 - driven.value
        return inner(*args, **kwargs)

    monkeypatch.setattr(b.client, "send_command", wobble)
    stamp = b.fingerprint()
    assert all(b.fingerprint() == stamp for _ in range(3))
    write(call, [dict(op="set", track=0, field="volume", value=0.5)])
    assert call("rollback")["verified"] and b.fingerprint() == stamp
    # Taking the modulator away is still a change.
    driven.is_enabled = True
    assert b.fingerprint() != stamp


def test_refusal_names_what_changed(session):
    b, sim, call = session
    write(call, [dict(op="set", track=0, field="volume", value=0.5)])
    control = sim.song.tracks[0].devices[0].parameters[-1]
    control.value = 0.25
    with pytest.raises(ToolError, match=f"Set changed.*Changed: .*{control.name}"):
        call("rollback")


def test_changes_are_readable():
    def track(value, clips):
        controls = [dict(name="Decay", value=value)]
        device = dict(name="Verb", parameters=controls)
        return dict(tracks=[dict(name="Bell", devices=[device], clips=clips)])

    assert list(changes(track(1, []), track(2, []))) == [
        "Bell > Verb > Decay > value: 1 to 2"
    ]
    assert list(changes(track(1, []), track(1, [{}]))) == ["Bell > clips: 0 to 1 items"]


def test_track_inspection_lists_each_sample_once(session):
    b, sim, _ = session
    sim.song.create_audio_track(-1)
    index = len(sim.song.tracks) - 1
    for at, path in ((0, r"C:\a.wav"), (4, r"C:\b.wav"), (8, r"C:\a.wav")):
        sim.song.tracks[-1].create_audio_clip(path, at)
    info = track_ops.inspect_track(b, index)
    assert info["files"] == [r"C:\a.wav", r"C:\b.wav"]
    assert [c["file"] for c in info["clips"]] == [0, 1, 0]


def test_hear_reports_playable_length(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    token, take = uuid.uuid4().hex, uuid.uuid4().hex
    folder = tmp_path / token / "evidence" / take / "audio"
    folder.mkdir(parents=True)
    (folder / "quality.json").write_text("{}")
    sf.write(folder / "range.wav", np.zeros((16 * 8000, 2)), 8000)
    with pytest.raises(ToolError, match=r"plays 16\.00 s"):
        asyncio.run(
            api.app.call_tool("hear", dict(session=token, take=take, offset=16))
        )


def test_verified_echo_controls():
    device = ET.fromstring(
        "<Echo><Feedback><Manual Value='0.75'/><AutomationTarget Id='7'/></Feedback></Echo>"
    )
    node, low, high, unit, _ = envelopes.resolve(device, "Feedback", None)
    assert node.tag == "Feedback" and (low, high, unit) == (0, 1, "fraction")
    with pytest.raises(RuntimeError, match="No verified saved units"):
        envelopes.resolve(device, "Unknown", None)


def test_copy_can_skip_clips_crossing_the_edge(session):
    b, _, call = session
    lead = write(call, [PART, dict(MORE, repeat=1)], "a")["aliases"]["lead"]
    stamp = b.fingerprint()
    assert spans(b, lead) == [(0, 8), (8, 12)]
    op = dict(op="copy", bar=2, bars=2, to_bar=9, crossing="skip")
    result = write(call, [op], "b")
    assert len(result["left_out"]) == 1 and "bars 1 to 3" in result["left_out"][0]
    assert spans(b, lead) == [(0, 8), (8, 12), (36, 40)]
    assert call("rollback", ticket=result["ticket"])["verified"]
    assert b.fingerprint() == stamp


def test_style_file(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path / "runs")
    path = tmp_path / "runs" / "style.md"

    def style(**kw):
        return json.loads(asyncio.run(api.app.call_tool("style", kw)).content[0].text)

    # Status stays quiet and creates nothing until there is something to say.
    assert styling.current(tmp_path / "runs") == {} and not path.exists()
    first = style()
    assert first == dict(path=str(path), style="")
    assert path.read_bytes() == styling.TEMPLATE.read_bytes()
    assert styling.current(tmp_path / "runs") == {}

    style(add="- Bass lands on  beat 1", section="groove")
    style(add="Name the sub Sub", section="Names")
    style(add="Name the sub Sub")
    text = style(add="Loud intro", section="Extras")["style"]
    assert text == (
        "## Names\n- Name the sub Sub\n## Groove\n- Bass lands on beat 1\n"
        "## Extras\n- Loud intro"
    )
    replaced = style(remove="- Bass lands on beat 1", add="Bass may avoid beat 1")
    assert "## Groove\n- Bass may avoid beat 1\n" in replaced["style"]
    assert "Loud" not in style(remove="loud intro")["style"]
    assert "Examples to copy" in path.read_text(encoding="utf8")
    before = path.read_bytes()
    for bad, message in (
        (dict(remove="Not there"), "0 lines match"),
        (dict(remove=""), "0 lines match"),
        (dict(remove="## Names"), "0 lines match"),
        (dict(add=" "), "one short preference"),
        (dict(add="x" * 241), "one short preference"),
        (dict(add="hidden <!--"), "one short preference"),
    ):
        with pytest.raises(ToolError, match=message):
            style(**bad)
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["style.md"]


def test_style_keeps_owner_edits(tmp_path):
    path = tmp_path / "style.md"
    # Notepad: a byte order mark, Windows line ends and a section commented out.
    path.write_bytes(
        "\ufeff# Mine\r\n\r\nKeep it warm é\r\n<!--\r\n## Mix\r\n- Old rule\r\n-->\r\n"
        "## Names\r\n* Sub\r\n\r\n## Avoid\r\n".encode()
    )
    assert styling.current(tmp_path) == dict(style="Keep it warm é\n## Names\n* Sub")
    with pytest.raises(RuntimeError, match="0 lines match"):
        styling.update(tmp_path, remove="Old rule")
    styling.update(tmp_path, add="Reese", section="Names")
    out = styling.update(tmp_path, add="Quiet shaker", section="Mix")["style"]
    assert out.endswith("* Sub\n- Reese\n## Mix\n- Quiet shaker")
    raw = path.read_bytes()
    assert b"- Old rule\r\n-->\r\n## Names\r\n* Sub\r\n- Reese\r\n\r\n## Avoid" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")

    path.write_text("\n".join(f"- line {i} " + "x" * 90 for i in range(40)))
    cut = styling.current(tmp_path)["style"]
    assert len(cut) < styling.LIMIT + 90 and "Cut at 3000" in cut
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="would pass 3000"):
        styling.update(tmp_path, add="One more")
    assert path.read_bytes() == before
    styling.update(tmp_path, remove="line 3 " + "x" * 90)
    path.write_bytes(b"- caf\xe9")
    assert "UTF-8" in styling.current(tmp_path)["style_problem"]


def test_status_sends_style_with_overview_only(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    (tmp_path / "style.md").write_text("## Names\n- Sub\n")

    class Live:
        def song(self):
            return dict(file_path="")

        def inspect(self):
            return dict(song=self.song())

        def get(self, *args):
            return []

    monkeypatch.setattr(api, "live", Live)
    monkeypatch.setattr(efficient, "overview", lambda *a: {})
    assert "style" not in asyncio.run(api.remix_status())
    status = asyncio.run(api.remix_status(overview=True))
    assert status["style"] == "## Names\n- Sub" and status["protected"]


def test_personal_style_stays_out_of_git():
    root = Path(api.__file__).resolve().parent.parent
    if not (root / ".git").exists() or not shutil.which("git"):
        pytest.skip("Not a Git checkout")

    def ignored(name):
        return not subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", name], cwd=root
        ).returncode

    for name in ("style.md", "app/style.md", "docs/Style.md", "style - Copy.md"):
        assert ignored(name), name
    assert ignored("work/sessions/style.md")
    assert not ignored("app/style-template.md")
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.split("\n")
    assert [n for n in tracked if Path(n).name.lower().startswith("style")] in (
        [],
        ["app/style-template.md"],
    )
    assert styling.brief(styling.TEMPLATE.read_text(encoding="utf8")) == ""
