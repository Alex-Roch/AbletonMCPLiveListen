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
    sm.plan([v, dict(v, name="air", nested=True)], [dict(pitch=38)], True)
    slicing = dict(path="a", mode="slicing", regions=16)
    sm.plan([slicing], [dict(pitch=36), dict(pitch=51)], False)
    with pytest.raises(CheckFailed, match="unloaded"):
        sm.plan([slicing], [dict(pitch=52)], False)
    with pytest.raises(CheckFailed, match="unloaded"):
        sm.plan([v], [dict(pitch=42)], True)


def test_resolve_layers_through_instrument_and_drum_racks():
    def row(i, kind=None, **fields):
        return {"$id": i, "name": str(i), "class_name": kind, **fields}

    root = row(1, sm.GROUP)
    data = {
        1: [row(2)],
        2: [row(3, sm.RACK)],
        3: [row(4, in_note=46), row(5, in_note=46)],
        4: [row(6, sm.SIMPLER)],
        5: [row(7, sm.GROUP)],
        7: [row(8)],
        8: [row(9, sm.SIMPLER)],
    }

    def populate(jobs):
        for parent, key, path, _ in jobs:
            assert path == f"id {parent['$id']} {key}"
            parent[key] = deepcopy(data[parent["$id"]])

    b = Mock()
    b.populate = populate
    assert [d["$id"] for d, _, _ in sm.targets(b, root, 46)] == [6, 9]
    d, ch, route = sm.resolve(b, root, 46, 9)
    assert d["$id"] == 9 and ch["$id"] == 5
    assert [x["chain_id"] for x in route] == [2, 5, 8]
    assert "chains" not in root
    for note, ident in [(46, None), (38, 9), (46, 99)]:
        with pytest.raises(CheckFailed, match="ambiguous"):
            sm.resolve(b, root, note, ident)
    data[8] = [root]
    with pytest.raises(CheckFailed, match="rack tree"):
        sm.targets(b, root, None)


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


@pytest.mark.parametrize(
    "bad", [[0, 30, 30], [0, 40, 20], [1, 30, 50], [0, 25, 100], [0, 20, 40]]
)
def test_slice_guards(bad):
    st = dict(
        device=dict(playback_mode=2),
        sample=dict(
            start_marker=0, end_marker=100, slices=[0, 20, 40], slicing_style=2
        ),
    )
    with pytest.raises(CheckFailed):
        sm.validate_slices(st, dict(expected_slices=[0, 20, 40], slice_frames=bad))


def test_slice_preflight(target):
    st, spec, _ = target
    st["device"]["playback_mode"] = 2
    st["sample"].update(slices=[0, 2500, 5000], slicing_style=2)
    for patch in [
        dict(slice_frames=[0, 3000, 5000]),
        dict(expected_slices=[0, 2501, 5000], slice_frames=[0, 3000, 5000]),
        dict(expected_slices=[0, 2500, 5000], slice_frames=[0, 5000]),
        dict(expected_slices=[0, 2500, 5000], slice_frames=[0, 3000, 5000], gain=0.2),
    ]:
        with pytest.raises(CheckFailed):
            sm.prepare(None, dict(spec, patch=patch))
    with pytest.raises(ValidationError):
        sm.Change(slice_frames=[0, False])


def test_non_crossing_moves_and_partial_recovery():
    before = [0, 10, 20, 30, 40]
    after = [0, 5, 10, 40, 45]
    plan = sm.slice_plan(before, after, 2)
    assert plan == [
        ("move_slice", 10, 5),
        ("move_slice", 20, 10),
        ("move_slice", 40, 45),
        ("move_slice", 30, 40),
    ]
    assert sm.partial_map(before, plan, [0, 5, 10, 30, 40])
    assert not sm.partial_map(before, plan, [0, 6, 10, 30, 40])
    assert sm.partial_map(after, sm.slice_plan(after, before, 2), before)


def test_shared_choke_is_guarded(target, monkeypatch):
    st, spec, _ = target
    st["chain"] = {"$id": 4}
    monkeypatch.setattr(sm, "targets", lambda *a: [({}, st["chain"], [])] * 2)
    with pytest.raises(CheckFailed, match="several"):
        sm.prepare(None, dict(spec, patch=dict(choke=2)))


def test_create_manual_requires_first_frame_and_matching_notes(monkeypatch):
    monkeypatch.setattr(
        sm, "source", lambda path: dict(size=100, frames=2000, rate=24000)
    )
    voice = dict(mode="slicing", path="a", slice_frames=[0, 1000])
    sm.plan([voice], [dict(pitch=37)], False)
    with pytest.raises(CheckFailed, match="First cut"):
        sm.plan([dict(voice, slice_frames=[1, 1000])], [], False)
    with pytest.raises(CheckFailed, match="unloaded"):
        sm.plan([voice], [dict(pitch=38)], False)
    with pytest.raises(CheckFailed, match="regions or"):
        sm.plan([dict(voice, regions=2)], [], False)


def test_manual_slice_rollback_after_partial_batch(target):
    st, spec, _ = target
    st["device"]["playback_mode"] = 2
    st["sample"].update(slices=[0, 2500, 5000], slicing_style=3)
    spec.update(patch=dict(expected_slices=[0, 2500, 5000], slice_frames=[0, 4000]))
    tx = dict(spec=spec, before=sm.prepare(None, spec))
    b = Mock()

    def batch(name, args):
        assert name == "batch" and args["stop_on_error"]
        cmd = args["commands"][0]["params"]
        assert cmd["path"] == "id 7 sample"
        if cmd["method"] == "remove_slice":
            st["sample"]["slices"].remove(cmd["args"][0])
            return dict(failed=1, results=[])
        assert cmd["method"] == "insert_slice" and cmd["args"] == [2500]
        st["sample"]["slices"].insert(1, 2500)
        return dict(failed=0, results=[{}])

    b.send_command.side_effect = batch
    with pytest.raises(CheckFailed, match="update failed"):
        sm.edit(b, tx)
    assert st["sample"]["slices"] == [0, 5000]
    sm.restore(b, tx)
    assert st == tx["before"]["voice"]
    st["sample"]["slices"] = [0, 4001]
    with pytest.raises(CheckFailed, match="Unexpected"):
        sm.restore(b, tx)
