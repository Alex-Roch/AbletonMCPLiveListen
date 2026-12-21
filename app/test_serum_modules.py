"""Serum module tests use synthetic wavetables and no commercial assets."""

from pathlib import Path
import numpy as np
import pytest
import soundfile as sf
import serum2_preset_loader as loader
import test_serum_design as base
import serum_design as sd
import serum_modules as sm
import presets

bridge = base.bridge


def wave(b):
    key = "Round.wav"
    sf.write(b.folder / "Tables" / key, np.sin(np.arange(4096) * np.pi / 1024), 44100)
    return key


def test_modules(bridge):
    key = wave(bridge)
    assert sm.search("rou", 1) == [dict(key=key, cycles=2)]
    plan = sm.Modules(
        tables={"a": key},
        lfos=[dict(lfo=1, points=[[0, 1, 0.25], [0.4, 0.1], [1, 1]], division="1/8")],
        matrix=[
            dict(
                source="lfo1",
                aux="velocity",
                amount=-42,
                target="osc_a_wt_pos",
                bipolar=True,
            ),
            dict(source="macro1", target="filter1_cutoff", amount=27, slot=1),
        ],
        effects=[
            dict(kind="chorus", params={"wet": 15}),
            dict(kind="delay", params=dict(wet=20, seconds=0.25)),
        ],
    )
    z = sd.design(bridge, "Test", "test", {}, modules=plan)
    m = sd.profile(bridge, z["key"], modules=True)["modules"]
    assert m["lfos"]["1"]["points"][0] == [0, 1, 0.25]
    assert (
        m["matrix"]["2"]["source"] == "lfo1" and m["matrix"]["2"]["aux"] == "velocity"
    )
    assert m["matrix"]["1"]["target"] == "filter1_cutoff"
    assert m["tables"]["a"] == key
    assert [x["module"] for x in m["effects"]] == ["FXChorus", "FXDelay"]
    t = loader.decode_preset_bytes(Path(z["path"]).read_bytes())[1]
    assert (
        t["ModSlot1"]["source"] == [6, 16]
        and t["ModSlot1"]["plainParams"]["kParamBipolar"] == 1
    )
    assert t["LFO0"]["curveData"]["numPoints"] == 2
    assert t["Oscillator0"]["WTOsc0"]["numFrames"] == 4096
    assert t["FXRack0"]["FX"][1]["FXDelay"]["plainParams"]["kParamTimeR"] == 0.25
    sm.apply(
        t,
        sm.Modules(
            remove_routes=[1],
            effects=[dict(kind="hall", params={"wet": 25})],
            replace_fx=True,
        ),
    )
    assert "1" not in sm.describe(t)["matrix"]
    assert len(sm.describe(t)["effects"]) == 1
    assert "effects" in sm.compare(
        loader.decode_preset_bytes(Path(z["path"]).read_bytes())[1], t
    )
    y = sd.design(
        bridge, "Var", "change release", {"env1_release": 0.2}, z["key"], z["sha256"]
    )
    sf.write(bridge.folder / "Tables" / key, np.ones(2048) * 0.25, 44100)
    for patch in (z, y):
        with pytest.raises(RuntimeError, match="Wavetable changed"):
            sm.verify_tables(bridge, patch)


@pytest.mark.parametrize(
    "args",
    [
        dict(lfos=[dict(lfo=1, points=[[0, 1], [0, 0.2], [1, 0]])]),
        dict(lfos=[dict(lfo=1, points=[[0.4, 1], [1, 0]])]),
        dict(lfos=[dict(lfo=1, points=[[0, 1, 1.1], [1, 0]])]),
        dict(matrix=[dict(source="bad", target="osc_a_pan", amount=5)]),
        dict(matrix=[dict(source="lfo1", target="bad", amount=-5)]),
        dict(matrix=[dict(source="lfo1", target="osc_a_level", amount=60, slot=2)] * 2),
        dict(remove_routes=[1]),
        dict(effects=[dict(kind="hall", params={"decay": 100, "wet": 25})]),
        dict(
            effects=[
                dict(kind="delay", params={"feedback": 99, "wet": 25, "seconds": 0.25})
            ]
        ),
        dict(effects=[dict(kind="delay", params={"wet": 10})]),
        dict(effects=[dict(kind="chorus", params={"warp": 0.5})]),
        dict(tables={"a": "../Round.wav"}),
        dict(tables={"a": "C:/Round.wav"}),
        {},
    ],
)
def test_invalid(bridge, args):
    wave(bridge)
    with pytest.raises(RuntimeError):
        sd.design(bridge, "Test", "test", {}, modules=sm.Modules(**args))
    assert not (bridge.folder / presets.PATCHES).exists()


def test_protect_routings(bridge):
    _, t = sd.init("2.0.23")
    t["ModSlot3"] = dict(destModuleTypeString="FXDelay")
    with pytest.raises(RuntimeError, match="dependent"):
        sm.apply(t, sm.Modules(replace_fx=True))
    t["FXRack2"]["FX"] = [{"type": 0}]
    with pytest.raises(RuntimeError, match="dependent"):
        sm.apply(t, sm.Modules(replace_fx=True))
    sm.apply(t, sm.Modules(remove_routes=[4], replace_fx=True))
    assert t["FXRack2"]["FX"] == [{"type": 0}]
    t["Oscillator0"]["plainParams"] = {"kParamType": "kOsc_Sample"}
    with pytest.raises(RuntimeError, match="wavetable"):
        sm.apply(t, sm.Modules(tables={"a": wave(bridge)}))
    t["LFO0"] = {"pathData": {"custom": True}}
    with pytest.raises(RuntimeError, match="non-curve"):
        sm.apply(t, sm.Modules(lfos=[dict(lfo=1, points=[[0, 1], [1, 0]])]))


def test_fx_modulation(bridge):
    _, t = sd.init("2.0.23")
    effects = [
        dict(kind="distortion", params={"wet": 10}),
        dict(kind="eq", params={"low_db": -2}),
        dict(kind="delay", params={"wet": 0, "seconds": 0.22}),
    ]
    route = dict(source="velocity", amount=55, target="fx3_wet")
    sm.apply(t, sm.Modules(effects=effects, matrix=[route]))
    assert t["ModSlot0"]["destModuleID"] == 2
    assert t["ModSlot0"]["destModuleTypeString"] == "FXDelay"
    assert sm.describe(t)["matrix"]["1"]["target"] == "fx3_wet"
    with pytest.raises(RuntimeError, match="dependent"):
        sm.apply(t, sm.Modules(replace_fx=True))
    with pytest.raises(RuntimeError, match="Unsupported"):
        sm.apply(t, sm.Modules(matrix=[dict(route, target="fx2_wet")]))
    sm.apply(t, sm.Modules(replace_fx=True, remove_routes=[1]))
    assert not sm.describe(t)["effects"] and not sm.describe(t)["matrix"]
