"""Sampler boundaries, stale-object guards and rollback preconditions."""

from copy import deepcopy
from unittest.mock import Mock
import pytest
from pydantic import ValidationError
import samplers as sm
from listening import CheckFailed


def test_seconds_and_partial_trim():
    old = sm.sample_props(dict(in_seconds=0.005, out_seconds=0.41), 12000, 24000)
    assert old == dict(start_marker=120, end_marker=9839, gain=0.4)
    assert sm.sample_props(dict(out_seconds=0.5), 12000, 24000, old) == dict(
        old, end_marker=11999
    )
    with pytest.raises(CheckFailed):
        sm.sample_props(dict(in_seconds=0.41), 12000, 24000, old)


@pytest.mark.parametrize(
    "patch",
    [
        dict(note=128),
        dict(choke=17),
        dict(note=True),
        dict(mode="slicing"),
        dict(gain=float("nan")),
        dict(pitch=1),
    ],
)
def test_bad_pad(patch):
    with pytest.raises(ValidationError):
        sm.Pad(**(dict(name="rim", note=38, path="a") | patch))


def test_plan_targets(monkeypatch):
    source = Mock(return_value=dict(size=100, frames=2000, rate=24000))
    monkeypatch.setattr(sm, "source", source)
    v = dict(path="a", name="rim", mode="one_shot", note=38)
    assert list(sm.plan([v, dict(v, note=42)], [dict(pitch=42)], True)) == ["a"]
    source.assert_called_once_with("a")
    with pytest.raises(CheckFailed, match="unique"):
        sm.plan([v, v], [], True)
    slicing = dict(path="a", mode="slicing", regions=16)
    sm.plan([slicing], [dict(pitch=36), dict(pitch=51)], False)
    with pytest.raises(CheckFailed, match="unloaded"):
        sm.plan([slicing], [dict(pitch=52)], False)
    with pytest.raises(CheckFailed, match="unloaded"):
        sm.plan([v], [dict(pitch=42)], True)


def test_reject_layered_empty_and_nested():
    b = Mock()
    obj = {"$id": 1, "class_name": sm.RACK}
    chain = {"$id": 2, "in_note": 38}
    for rows in ([], [chain, chain]):
        b.get.return_value = rows
        with pytest.raises(CheckFailed, match="unlayered"):
            sm.resolve(b, obj, 38)
    b.get.side_effect = [[chain], [dict(class_name="InstrumentGroupDevice")]]
    with pytest.raises(CheckFailed, match="direct"):
        sm.resolve(b, obj, 38)


@pytest.fixture
def target(monkeypatch, tmp_path):
    path = tmp_path / "prior.wav"
    path.write_bytes(b"prior")
    obj = {"$id": 7, "class_name": sm.SIMPLER, "playback_mode": 0}
    sample = dict(
        file_path=str(path),
        length=24000,
        sample_rate=24000,
        gain=0.5,
        start_marker=0,
        end_marker=23999,
        warping=False,
        slices=[],
        slicing_style=0,
    )
    params = [
        dict(
            name="Transpose",
            value=0,
            automation_state=0,
            is_enabled=True,
            min=-48,
            max=48,
        )
    ]
    st = dict(device=obj, sample=sample, params=params, chain=None, markers=[])
    monkeypatch.setattr(sm, "device_at", lambda *a: obj)
    monkeypatch.setattr(sm, "state", lambda *a: deepcopy(st))
    monkeypatch.setattr(
        sm, "source", lambda path: dict(path=path, sha256=sm.sha(sm.Path(path)))
    )
    spec = dict(device_id=7, track=1, device=0, pad=None, patch=dict(gain=0.2))
    return st, spec, path


def test_preflight(target):
    st, spec, _ = target
    with pytest.raises(CheckFailed, match="changed"):
        sm.prepare(None, dict(spec, device_id=8))
    with pytest.raises(CheckFailed, match="unchanged"):
        sm.prepare(None, dict(spec, patch=dict(gain=0.5)))
    with pytest.raises(CheckFailed, match="Choke"):
        sm.prepare(None, dict(spec, patch=dict(choke=2)))
    st["params"][0]["automation_state"] = 1
    with pytest.raises(CheckFailed, match="automated"):
        sm.prepare(None, dict(spec, patch=dict(semitones=4)))
    st["sample"]["warping"] = True
    with pytest.raises(CheckFailed, match="warped"):
        sm.prepare(None, dict(spec, patch=dict(path=st["sample"]["file_path"])))


def test_changed_media_and_human_edit_preserved(target):
    st, spec, path = target
    tx = dict(spec=spec, before=sm.prepare(None, spec))
    path.write_bytes(b"new")
    with pytest.raises(CheckFailed, match="file changed"):
        sm.edit(None, tx)
    assert "owned" not in tx
    st["sample"]["gain"] = 0.2
    tx["result"] = deepcopy(st)
    with pytest.raises(CheckFailed, match="file changed"):
        sm.restore(None, tx)
    st["sample"]["gain"] = 0.7
    with pytest.raises(CheckFailed, match="after edit"):
        sm.restore(None, tx)


def test_readback_rejects_ignored_write(target):
    st, spec, _ = target
    b = Mock()
    b.send_command.return_value = dict(failed=0, results=[{}])
    with pytest.raises(CheckFailed, match="readback"):
        sm.edit(b, dict(spec=spec, before=sm.prepare(b, spec)))
    b.send_command.assert_called_once()


def test_nested_fingerprint():
    def read(gain, identifier):
        b = Mock()
        data = {
            "chains": [{"$id": 2, "in_note": 42}],
            "devices": [{"$id": 3, "class_name": sm.SIMPLER}],
            "parameters": [],
            "voice": {"sample": {"$id": identifier}},
            "sample": {"$id": identifier, "gain": gain},
        }

        def populate(jobs):
            for obj, key, *_ in jobs:
                obj[key] = data[key]

        b.populate = populate
        tracks = [dict(devices=[{"class_name": sm.RACK, "$id": 1}])]
        sm.fingerprint_samples(b, tracks)
        return tracks

    assert read(0.5, 1) == read(0.5, 2)
    assert read(0.5, 1) != read(0.6, 1)
