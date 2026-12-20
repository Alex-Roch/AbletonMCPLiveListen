import asyncio
import base64
import io
from pathlib import Path
from unittest.mock import Mock

import numpy as np
from pydantic import ValidationError
import pytest
import soundfile as sf

import audio_clips as ac
import companion
from listening import CheckFailed, Range


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "pluck.wav"
    sf.write(path, np.sin(np.arange(48000) * 0.1) * 0.25, 24000)
    return str(path)


def plan(*rows):
    return ac.plan(dict(name="test", regions=list(rows)), Range(2, 1, 120))


def test_sample_copy_and_preview(sample, tmp_path):
    src = ac.source(sample)
    assert src["frames"] == 48000 and src["channels"] == 1
    data = asyncio.run(companion.hear_sample(sample, 0.5))[0]
    x, sr = sf.read(io.BytesIO(base64.b64decode(data.data)))
    assert sr == 24000 and x.shape == (36000, 2) and np.allclose(x[:, 0], x[:, 1])
    assert np.max(abs(x)) > 0.2
    dest = Path(ac.imported(tmp_path, src))
    assert dest != Path(sample) and ac.sha(dest) == src["sha256"]
    assert ac.imported(tmp_path, src) == str(dest)
    dest.write_bytes(b"unrelated")
    with pytest.raises(CheckFailed):
        ac.imported(tmp_path, src)
    assert dest.read_bytes() == b"unrelated" and ac.sha(Path(sample)) == src["sha256"]


def test_tape_pitch_and_warp(sample):
    p = plan(
        dict(
            path=sample,
            at=1,
            in_seconds=0.125,
            out_seconds=0.625,
            warp="tones",
            beats=2,
            semitones=-7,
        ),
        dict(path=sample, at=0, in_seconds=0.25, out_seconds=1.25, semitones=12),
    )
    assert len(p["files"]) == 1
    a, b = p["events"]
    assert (a["start"], a["end"], a["left"], a["right"]) == (4, 5, 0.25, 1.25)
    assert (b["start"], b["end"], b["left"], b["right"], b["full"]) == (
        5,
        7,
        0.5,
        2.5,
        8,
    )


@pytest.mark.parametrize(
    "props",
    [
        dict(in_seconds=2),
        dict(out_seconds=2.2),
        dict(semitones=-12),
        dict(warp="re_pitch", cents=1),
        dict(beats=1),
        dict(warp="other"),
        dict(gain=1.1),
        dict(cents=50),
        dict(semitones=49),
        dict(warp="beats", beats=float("nan")),
    ],
)
def test_bad_regions(sample, props):
    with pytest.raises((ValidationError, CheckFailed)):
        plan(dict(path=sample, at=0, **props))


def test_sequence_conflicts(sample):
    row = dict(path=sample, at=0)
    for items in ([], [row, row], [row] * 33, [dict(path="relative.wav", at=0)]):
        with pytest.raises(CheckFailed):
            plan(*items)


def original():
    clip = dict(
        name="Test",
        warping=True,
        warp_mode=0,
        pitch_coarse=4,
        pitch_fine=0.0,
        start_time=4.0,
        end_time=6.0,
        muted=False,
        looping=False,
        **ac.bounds(0.0, 2.0),
    )
    clip["$id"] = 48
    return dict(
        track={"$id": 7},
        clip=clip,
        others=[{"$id": 8}],
        markers=[dict(beat_time=0, sample_time=0)],
    )


def test_clip_edit_refuses_conflicts(monkeypatch):
    info = original()
    read = Mock(return_value=info)
    monkeypatch.setattr(ac, "inspect", read)

    def edit(clip_id=48, **props):
        spec = dict(
            track=1, clip=0, clip_id=clip_id, patch=ac.Patch(**props).model_dump()
        )
        return ac.edit_plan(None, spec, Range(2, 1, 120))

    with pytest.raises(CheckFailed):
        edit(90, warp="complex")
    with pytest.raises(CheckFailed):
        edit(trim_end=2)
    with pytest.raises(CheckFailed):
        edit(semitones=4)
    assert edit(trim_start=0.25, trim_end=0.5, warp="complex_pro")["changes"] == dict(
        warp_mode=6, **ac.bounds(0.25, 1.5)
    )
    info["clip"]["looping"] = True
    with pytest.raises(CheckFailed):
        edit(trim_start=0.25)
    info["clip"]["warping"] = False
    with pytest.raises(CheckFailed):
        edit(semitones=5)


def test_clip_inverse_preserves_foreign_changes(monkeypatch):
    before = original()
    before["changes"] = {"pitch_coarse": 5}
    tx = dict(spec=dict(track=0, clip=0), before=before)
    b = Mock()
    now = original()
    monkeypatch.setattr(ac, "inspect", lambda *args: now)
    now["clip"]["pitch_coarse"] = 6
    with pytest.raises(CheckFailed):
        ac.change(b, tx, inverse=True)
    now["clip"]["pitch_coarse"] = 5
    now["markers"].append(dict(beat_time=4, sample_time=2))
    with pytest.raises(CheckFailed):
        ac.change(b, tx, inverse=True)
    b.send_command.assert_not_called()


def test_live_shadow_marker_and_anchor_validation(tmp_path, sample, monkeypatch):
    b = Mock(expected=tmp_path / "Copy.als")
    tx = dict(before=plan(dict(path=sample, at=0, warp="tones", beats=3.5)))
    t = {"$id": 4}
    b.send_command.return_value = {"result": {"$id": 80}}
    monkeypatch.setattr(ac, "write", Mock())
    fit = Mock(return_value={"length_beats": 3.5})
    monkeypatch.setattr(ac.live, "fit_audio_clip", fit)
    m = [
        dict(beat_time=0, sample_time=0),
        dict(beat_time=3.5, sample_time=2),
        dict(beat_time=3.53125, sample_time=2.015625),
    ]
    monkeypatch.setattr(ac, "markers", lambda *_: m)

    def read(*args):
        if tx["expected_audio"]:
            return tx["expected_audio"][0]
        return dict(
            file_path=ac.imported(tmp_path, tx["before"]["files"][sample]),
            is_midi_clip=False,
            warping=True,
        )

    b.get.side_effect = read
    ac.arrange(b, tx, t)
    assert tx["audio_ids"] == [80]
    fit.assert_called_once_with("id 80", True, 0.875)
    m[1]["beat_time"] = 3.25
    with pytest.raises(CheckFailed, match="warp map"):
        ac.arrange(b, tx, t)
