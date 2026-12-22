import asyncio
import base64
import io
from pathlib import Path
import sys
import numpy as np
import pytest
import soundfile as sf
import companion as api
from bridge import idle
from listening import Range, compare, excerpt, stats
from groove import build, render
from demo import simulated
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_remix_reservation_protects_source_and_detects_change(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    with simulated(tmp_path / "sim") as (b, sim):
        source = b.expected
        reservation = api.reserve(source)
        copy = Path(reservation["save_as"])
        copy.write_bytes(source.read_bytes())
        with pytest.raises(RuntimeError, match="Wrong live_set"):
            api.bind(b, reservation["session"])
        sim.song.file_path = str(copy)
        assert api.bind(b, reservation["session"]).expected == copy
        source.write_text("independent human save")
        with pytest.raises(RuntimeError, match="Original changed"):
            api.bind(b, reservation["session"])


def test_whole_audio_clip_and_cursor_rounding(tmp_path):
    from MCP_Server import fake_live

    with simulated(tmp_path / "sim") as (b, sim):
        clip = fake_live.FakeClip("Test", midi=False)
        clip.start_time = 0.0
        clip.end_time = 4.0
        sim.song.tracks[2].arrangement_clips.append(clip)
        snap = b.notes(2, 0, True)
        target = (snap["clip"]["$id"], None)
        stamp = b.fingerprint(target)
        sim.song.current_song_time += 0.00000005
        ticket = b.change(2, 0, None, True)
        assert clip.muted and b.fingerprint(target) == stamp
        b.revert(ticket)
        assert b.notes(2, 0, True) == snap


def test_upstream_render_with_simulated_recorder(tmp_path, monkeypatch):
    from MCP_Server import extended_tools, fake_live
    from bridge import stable

    monkeypatch.setattr(extended_tools, "SETTLE_S", 0.23)
    with simulated(tmp_path / "sim") as (b, sim):
        song = sim.song
        song.tracks[1].arm = True
        song.metronome = True
        song.loop = True
        song.current_song_time = 4.0
        song.start_time = 4.0
        stop = song.stop_playing

        def finish():
            stop()
            dest = song.tracks[-1]
            assert dest.arm and dest.input_routing_type.display_name == "Resampling"
            assert not any(t.arm for t in song.tracks[:-1])
            clip = fake_live.FakeClip("Test", midi=False)
            clip.start_time = song.start_time
            clip.end_time = song.current_song_time
            clip.file_path = str(tmp_path / "fake.wav")
            frames = round((clip.end_time - clip.start_time) * 12000)
            tone = 0.1 * np.sin(np.arange(frames) * 0.12)
            sf.write(clip.file_path, np.column_stack([tone, tone]), 24000)
            dest.arrangement_clips.append(clip)

        monkeypatch.setattr(song, "stop_playing", finish)
        state = b.state()
        result = asyncio.run(b.capture(2, 1, 0))
        assert extended_tools.SETTLE_S == 0.23
        assert result["report"]["requested_frames"] == [0, 48000]
        assert stable(b.state()) == stable(state)
        b.taking = True
        b.owns_transport = False
        b.song_id = state["song"]["$id"]
        song.record_mode = True
        song.is_playing = True
        with pytest.raises(RuntimeError):
            b.send_command("lom_call", {"path": "live_set", "method": "stop_playing"})
        assert song.is_playing and song.record_mode
        song.is_playing = False
        song.record_mode = False


@pytest.mark.parametrize(
    "flag",
    "record_mode is_playing session_record back_to_arranger punch_in punch_out".split(),
)
def test_unsafe_transport(flag):
    s = dict.fromkeys(
        "record_mode is_playing session_record back_to_arranger punch_in punch_out".split(),
        False,
    )
    idle(s)
    for value in (True, None, {"$error": "unavailable"}):
        with pytest.raises(RuntimeError):
            idle(dict(s, **{flag: value}))


def test_copy_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    dest = api.reserve()
    path = Path(dest["save_as"])
    with simulated(tmp_path / "sim") as (b, sim):
        with pytest.raises(RuntimeError):
            api.bind(b, dest["session"])
        path.touch()
        with pytest.raises(RuntimeError):
            api.bind(b, dest["session"])
        sim.song.file_path = str(path)
        assert api.bind(b, dest["session"]).expected == path
        sim.song.record_mode = True
        with pytest.raises(RuntimeError):
            asyncio.run(b.capture(1, 1))
        assert len(sim.song.tracks) == 3 and sim.song.record_mode


def test_protocol_edit_revert_and_conflict(tmp_path):
    with simulated(tmp_path / "sim") as (b, sim):
        samples = tmp_path / "samples"
        ids = asyncio.run(build(b, samples))
        i = ids["Rim"]
        original = b.notes(i, 0)

        def mix(name):
            return render(b, ids, samples, tmp_path / name, Range(3, 2, 120))

        a = mix("a")
        t = b.change(i, 0, original["notes"][5]["note_id"], True)
        c = mix("b")
        assert c["requested"] != a["requested"]
        assert compare(tmp_path / "a", tmp_path / "b", True)["lag_frames"] == 0
        t2 = b.change(i, 0, original["notes"][4]["note_id"], True)
        with pytest.raises(RuntimeError, match="Conflict"):
            b.revert(t)
        b.revert(t2)
        b.revert(t)
        assert b.notes(i, 0) == original
        assert mix("restored")["requested"] == a["requested"]
        assert len(sim.song.tracks) == 8


def test_coverage_and_faults(tmp_path):
    r = Range(2, 1, 120, (3, 4), 1, 1)
    assert (r.first, r.start, r.end, r.length) == (0, 3, 6, 7)
    sr = 24000
    x = np.zeros((sr * 4, 2))
    raw = tmp_path / "file.wav"

    def trial(name, data):
        sf.write(raw, data, sr, subtype="FLOAT")
        return excerpt(raw, r, tmp_path / name, 0, 0.4, "unit")

    with pytest.raises(RuntimeError, match="Silent"):
        trial("silence", x)
    with pytest.raises(RuntimeError, match="Short"):
        trial("short", x[:sr])
    with pytest.raises(RuntimeError, match="stereo"):
        trial("mono", x[:, 0])
    x[40000] = [1.05, -1]
    a = trial("good", x)
    assert a["requested"]["at_full_scale"] == 2 and a["requested_frames"] == [
        36000,
        72000,
    ]
    assert sf.info(tmp_path / "good" / "with-tail.wav").frames == 48000
    trial("late", np.roll(x, 300, axis=0))
    with pytest.raises(RuntimeError, match="alignment"):
        compare(tmp_path / "good", tmp_path / "late")
    with pytest.raises(RuntimeError):
        stats(np.array([[np.nan, 0]]))
    with pytest.raises(RuntimeError):
        excerpt(raw, r, tmp_path / "error", 0.5, 1, "unit")
    with pytest.raises(RuntimeError):
        Range(0, 1, 120)


def test_audio_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path)
    session, take = "a" * 32, "b" * 32
    path = tmp_path / session / "evidence" / take / "audio"
    path.mkdir(parents=True)
    (path / "quality.json").write_text("{}")
    sf.write(path / "range.wav", np.ones((44100, 2)) * 0.1, 44100)
    res = asyncio.run(api.app.call_tool("hear", dict(session=session, take=take)))
    assert res.content[0].type == "audio"
    info = sf.info(io.BytesIO(base64.b64decode(res.content[0].data)))
    assert info.channels == 2 and info.samplerate == 24000 and info.frames == 24000


def test_stdio():
    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-B", str(api.HERE / "companion.py"), "serve"],
            env={"PYTHONPATH": str(Path(api.connection.__file__).resolve().parents[1])},
        )
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                schemas = {t.name: t.input_schema for t in tools.tools}
                clone = schemas["compose_batch"]["$defs"]["Clone"]
                assert {"member_aliases", "session_clips"} <= clone["properties"].keys()
                assert "session_clips" not in clone["required"]
                for schema in (
                    schemas["try_midi"],
                    schemas["compose_batch"]["$defs"]["Part"],
                ):
                    rows = schema["properties"]["notes"]["items"]["anyOf"]
                    compact = next(r for r in rows if r.get("type") == "array")
                    assert {"type": "number"} in compact["items"]["anyOf"]
                    assert compact["minItems"] == compact["maxItems"] == 4
                assert {
                    "compose_batch",
                    "listen_preview",
                    "inspect_set",
                    "try_mute",
                    "hear",
                    "decision",
                    "try_instrument",
                    "try_midi",
                    "try_effect",
                    "device_parameters",
                    "favorite_devices",
                    "plugin_search",
                    "register_copy",
                    "preset_search",
                    "serum_profile",
                    "serum_tables",
                    "serum_samples",
                    "serum_import",
                    "serum_synthesize",
                    "serum_design",
                    "try_preset",
                    "complete_preset",
                    "try_plugin",
                    "try_velocity_ramp",
                    "expression_targets",
                    "stage_expression",
                    "compare_expression",
                    "complete_plugin",
                    "parameter_scale",
                    "try_parameter",
                    "try_edit_notes",
                    "try_automation",
                    "automation_targets",
                    "stage_device_automation",
                    "compare_device_automation",
                    "device_automation_timing",
                } <= names
                assert not {"lom_set_property", "run_batch", "undo"} & names

    asyncio.run(exercise())


def test_transaction_and_invalidation(tmp_path, monkeypatch):
    from cycle import audition, decide

    with simulated(tmp_path / "sim") as (b, sim):
        samples = tmp_path / "sounds"
        ids = asyncio.run(build(b, samples))
        original = b.notes(ids["Rim"], 0)
        target = original["notes"][5]["note_id"]
        count = 0

        async def mock_capture(bar, bars, pre, tail):
            nonlocal count
            count += 1
            dest = tmp_path / str(count)
            report = render(
                b, ids, samples, dest, Range(bar, bars, 120, pre=pre, tail=tail)
            )
            return dict(directory=str(dest), report=report)

        monkeypatch.setattr(b, "capture", mock_capture)
        pair = asyncio.run(
            audition(b, ids["Rim"], 0, target, 3, 2, "Test mid-phrase space")
        )
        sim.song.tracks[0].mute = True
        with pytest.raises(RuntimeError, match="Set changed"):
            decide(b, pair["ticket"], "keep", "synthetic test", "test")
        decide(b, pair["ticket"], "revert", "stale", "test")
        assert b.notes(ids["Rim"], 0) == original and sim.song.tracks[0].mute

        async def fail_second(*args):
            if count == 3:
                raise RuntimeError("interrupted")
            return await mock_capture(*args)

        monkeypatch.setattr(b, "capture", fail_second)
        with pytest.raises(RuntimeError, match="interrupted"):
            asyncio.run(audition(b, ids["Rim"], 0, target, 3, 2, "Failed B take"))
        assert b.notes(ids["Rim"], 0) == original
