import asyncio
import struct
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
import soundfile as sf

import tap
from benchmark_tap import compare_routes
from listening import Range


def test_empty_placeholder_and_ambiguous_stream(tmp_path):
    placeholder = tmp_path / "GlassSteps0.wav"
    header = bytearray(84)
    for offset, value in [(0, b"RIFF"), (8, b"WAVE"), (52, b"fmt "), (76, b"data")]:
        header[offset : offset + 4] = value
    struct.pack_into("<HH", header, 60, 3, 2)
    struct.pack_into("<HH", header, 72, 8, 32)
    placeholder.write_bytes(header)
    assert tap.stream_head(tmp_path, set()) is None
    placeholder.write_bytes(header + bytes(4096))
    assert tap.stream_head(tmp_path, set())[0] == placeholder
    second = tmp_path / "GlassSteps1.wav"
    second.write_bytes(bytes(4180))
    with pytest.raises(RuntimeError, match="Ambiguous"):
        tap.stream_head(tmp_path, set())
    with pytest.raises(RuntimeError, match="stereo"):
        tap.stream_head(tmp_path, {placeholder})


@pytest.mark.parametrize(
    "volume,pan,state", [(0.7, 0, 0), (0.85, 0.15, 0), (0.85, 0, 1), (0.85, 0, 2)]
)
def test_non_neutral_main(volume, pan, state):
    b = Mock()
    b.read_many.return_value = [
        dict(value=volume, automation_state=state),
        dict(value=pan, automation_state=0),
    ]
    with pytest.raises(RuntimeError, match="resampling"):
        tap.clean_output(b)


def fixture(tmp_path):
    path = tmp_path / "Copy.als"
    path.touch()
    song = dict(
        file_path=str(path),
        is_playing=False,
        record_mode=False,
        session_record=False,
        back_to_arranger=False,
        punch_in=False,
        punch_out=False,
        loop=True,
        metronome=True,
        current_song_time=12,
        start_time=12,
        **{"$id": 10},
    )
    b = Mock(expected=path, folder=tmp_path)
    b.song.return_value = song
    b.state.return_value = dict(song=song)
    b.budget_files.return_value = []
    b.get.return_value = []
    b.read_many.return_value = [dict(value=v, automation_state=0) for v in (0.85, 0)]
    return b


def test_cancelled_browser_after_insert(tmp_path, monkeypatch):
    b = fixture(tmp_path)
    data = b"test"
    name = f"GS{tap.serum_rack.sha(data)[:16]} {tap.TITLE}"
    rack = {"name": name, "class_name": "AudioEffectGroupDevice", "$id": 19}
    monkeypatch.setattr(tap, "rack_bytes", lambda folder: data)
    monkeypatch.setattr(tap.serum_rack, "find", AsyncMock(return_value=5))
    b.tool = AsyncMock(side_effect=asyncio.CancelledError)
    b.get.side_effect = [[], [], [rack], [rack], []]
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tap.stream(b, [Range(1, 1, 120)]))
    b.send_command.assert_called_once_with(
        "lom_call", dict(path=tap.MAIN, method="delete_device", args=[0])
    )
    b.verify_restore.assert_called_once()
    assert not list(tmp_path.rglob("*.adg"))


def test_changed_main_refuses_delete(tmp_path):
    b = fixture(tmp_path)
    t = tap.Tap(b)
    t.rack = {"$id": 20}
    b.get.return_value = [{"$id": 21}]
    with pytest.raises(RuntimeError, match="Main chain"):
        t.remove()
    b.send_command.assert_not_called()


@pytest.mark.parametrize("recording", [True, False])
def test_interrupted_transport(tmp_path, monkeypatch, recording):
    b = fixture(tmp_path)
    t = tap.Tap(b)
    t.rack = {"$id": 19}
    b.get.return_value = [t.rack]
    b.send_command.return_value = b.client.send_command.return_value = {"failed": False}
    b.song.side_effect = [
        b.song.return_value,
        dict(b.song.return_value, record_mode=recording),
        b.song.return_value,
    ]
    monkeypatch.setattr(
        tap.asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(RuntimeError if recording else asyncio.CancelledError):
        asyncio.run(t.play(Range(1, 1, 120), tmp_path))
    assert b.client.send_command.call_count == int(not recording)


def test_timing_and_storage_guard(tmp_path):
    b = fixture(tmp_path)
    for spans in [
        [],
        [Range(1, 1, 240)],
        [Range(1, 1, 120)] * 9,
        [Range(1, 16, 120)] * 4,
    ]:
        with pytest.raises(RuntimeError):
            asyncio.run(tap.stream(b, spans))
    big = Mock(suffix=".wav")
    big.stat.return_value.st_size = 512 * 1024**2
    b.budget_files.return_value = [big]
    with pytest.raises(RuntimeError, match="budget"):
        asyncio.run(tap.stream(b, [Range(1, 1, 120)]))
    b.state.assert_not_called()


@pytest.mark.parametrize("loss", [True, False])
def test_prime_excluded_and_preset_removed(tmp_path, monkeypatch, loss):
    b = fixture(tmp_path)
    head = (tmp_path / "prime.wav", b"")
    second = (tmp_path / "take.wav", b"")
    monkeypatch.setattr(tap, "rack_bytes", lambda folder: b"rack")
    monkeypatch.setattr(tap.Tap, "attach", AsyncMock())
    play = AsyncMock(side_effect=[head, second])
    monkeypatch.setattr(tap.Tap, "play", play)
    monkeypatch.setattr(tap, "ready", Mock(return_value="info"))
    finalize = Mock(return_value="take")
    if loss:
        finalize.side_effect = tap.BufferLoss("possible splice")
    b.capture = AsyncMock(return_value="recovered")
    monkeypatch.setattr(tap, "finalize", finalize)
    result = asyncio.run(tap.stream(b, [Range(1, 1, 120)]))
    assert play.await_args_list[0].kwargs == {"prime": True}
    assert finalize.call_count == 1 and finalize.call_args.args[2] == second
    assert result["takes"] == (["recovered"] if loss else ["take"])
    assert b.capture.await_count == int(loss)
    assert second[0].with_suffix(".rejected.json").exists() == loss
    assert not list(tmp_path.rglob("*.adg"))
    assert b.mix_cache is None and b.candidate is None


def test_prime_refuses_out_of_bounds_start(tmp_path):
    b = fixture(tmp_path)
    t = tap.Tap(b)
    b.get.return_value = dict(song_length=32, last_event_time=32)
    with pytest.raises(RuntimeError, match="No room"):
        asyncio.run(t.play(Range(1, 1, 120), tmp_path, prime=True))
    b.send_command.assert_not_called()


def test_benchmark_detects_one_buffer_lag(tmp_path):
    x = np.random.default_rng(43).normal(0, 0.1, (44100, 2))

    def take(name, audio):
        d = tmp_path / name / "audio"
        d.mkdir(parents=True)
        sf.write(d / "range.wav", audio, 44100, subtype="FLOAT")
        return dict(
            directory=str(d),
            report=dict(request=dict(bar=1), requested=dict(at_full_scale=0)),
        )

    a = take("a", x)
    assert compare_routes(a, a)["lag_frames"] == 0
    assert compare_routes(take("b", np.roll(x, -512, axis=0)), a)["lag_frames"] == -512


@pytest.mark.parametrize("position", [512, 2560, 4096, 65536, 65600])
def test_discontinuity(tmp_path, position):
    x = np.sin(np.arange(88000) * 0.023)
    p = tmp_path / "test.wav"
    sf.write(p, np.column_stack([x, x]), 44100, subtype="FLOAT")
    tap.check_boundaries(p)
    y = np.delete(x, np.s_[position : position + 512])
    sf.write(p, np.column_stack([y, y]), 44100, subtype="FLOAT")
    with pytest.raises(RuntimeError, match="buffer loss"):
        tap.check_boundaries(p)
