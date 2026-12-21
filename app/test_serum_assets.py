"""Synthetic fixtures only. No Serum library is required."""

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import test_serum_design as base
import serum_assets as assets
import serum_design as sd
import serum_modules as sm

bridge = base.bridge
delay = dict(kind="delay", params=dict(wet=100, seconds=0.2))
hall = dict(kind="hall", params=dict(wet=25))


def test_synth(bridge):
    frames = [
        assets.Spectrum(amplitudes=[1, 0.2]),
        assets.Spectrum(amplitudes=[1, 0, 0.5], phases=[0, 0, 0.25]),
    ]
    z = assets.synthesize(bridge, "Test", frames, 9)
    assert assets.synthesize(bridge, "Test", frames, 9) == z
    assert sm.table_info(z["key"])["cycles"] == 9
    x, sr = sf.read(z["path"])
    assert sr == 44100 and np.max(abs(x)) == pytest.approx(0.95)
    spectra = np.fft.rfft(x.reshape(9, 2048))
    assert abs(spectra[0, 2] / spectra[0, 1]) == pytest.approx(0.2)
    assert abs(spectra[4, 3] / spectra[4, 1]) == pytest.approx(0.25)
    assert np.angle(spectra[-1, 3]) == pytest.approx(0, abs=1e-6)
    assert max(abs(spectra[:, 0])) < 0.0001
    Path(z["path"]).write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="changed"):
        assets.synthesize(bridge, "Test", frames, 9)


@pytest.mark.parametrize(
    "frames,cycles",
    [([], 2), ([[0, 0]], 2), ([[1], [-1]], 3), ([[2]], 1), ([[1]], 257)],
)
def test_invalid_spectra(frames, cycles):
    with pytest.raises(RuntimeError):
        assets.render([assets.Spectrum(amplitudes=f) for f in frames], cycles)


@pytest.mark.parametrize(
    "kind,params",
    [
        ("spectral", {"shift": 17, "transients": 1}),
        ("granular", {"length": 0.08, "density": 44, "pan": 25}),
    ],
)
def test_engines(bridge, kind, params):
    root = bridge.folder / "Samples"
    root.mkdir()
    path = root / "Sound.flac"
    sf.write(path, np.sin(np.arange(8192) * 0.12), 44100)
    assert assets.search("Sou", 1)[0]["key"] == path.name
    z = sd.design(
        bridge,
        "Voice",
        "new",
        {},
        modules=sm.Modules(
            engines={"a": dict(kind=kind, sample=path.name, params=params)}
        ),
    )
    report = sd.profile(bridge, z["key"], modules=True)
    assert report["modules"]["engines"]["a"]["frames"] == 8192
    assert report["modules"]["engines"]["a"]["kind"] == kind
    assert "osc_a_wt_pos" not in report["values"]
    y = sd.design(bridge, "Voice2", "change", dict(master=0.31), z["key"], z["sha256"])
    sf.write(path, np.sin(np.arange(8192) * 0.13), 44100)
    for entry in [z, y]:
        with pytest.raises(RuntimeError, match="Sample changed"):
            sm.verify_tables(bridge, entry)


@pytest.mark.parametrize(
    "mode,hz,num,kind",
    [
        ("lh", [440], 13, "FXSplit"),
        ("lmh", [250, 3500], 14, "FXSplit3"),
        ("ms", [], 15, "FXSplitMS"),
    ],
)
def test_buses(bridge, mode, hz, num, kind):
    branches = [[hall], [], [delay]] if mode == "lmh" else [[hall], [delay]]
    plan = sm.Modules(
        buses=[
            dict(bus=1, sends=dict(a=45, filter2=20), effects=[delay]),
            dict(bus=2, sends=dict(b=64), effects=[hall]),
        ],
        split=dict(mode=mode, hz=hz, branches=branches),
    )
    z = sd.design(bridge, "Wet", "wet", {}, modules=plan)
    _, _, tree = sd.source(bridge.folder, z["key"], sd.version())
    assert [f["type"] for f in tree["FXRack0"]["FX"]] == [num, 6, 4]
    assert tree["FXRack0"]["FX"][0][kind]["plainParams"]["kParamModuleCount1"] == 1
    assert tree["RoutingSlot6"]["plainParams"]["kParamFXBus1Level"] == 20
    assert tree["RoutingSlot1"]["plainParams"]["kParamFXBus2Level"] == 64
    assert sm.describe(tree)["buses"]["1"]["sends"]["a"] == 45
    sm.apply(tree, sm.Modules(buses=[dict(bus=1, sends=dict(a=0), replace=True)]))
    assert not tree["FXRack1"]["FX"] and tree["FXRack2"]["FX"]
    assert not sm.describe(tree)["buses"]["1"]["sends"]["a"]


@pytest.mark.parametrize(
    "args",
    [
        dict(split=dict(mode="lmh", hz=[80, 60], branches=[[hall], [], []])),
        dict(split=dict(mode="ms", hz=[100], branches=[[hall], []])),
        dict(split=dict(mode="lh", hz=[350], branches=[[], []])),
        dict(split=dict(mode="lh", hz=[350], branches=[[delay] * 8, []])),
        dict(buses=[dict(bus=1, sends={"a": 50})] * 2),
        dict(buses=[dict(bus=2, sends={"a": 120})]),
        dict(engines={"a": dict(kind="granular", sample="../x.flac")}),
        dict(engines={"b": dict(kind="spectral", sample="C:/x.wav")}),
    ],
)
def test_invalid(bridge, args):
    with pytest.raises(RuntimeError):
        sd.design(bridge, "Bad", "test", {}, modules=sm.Modules(**args))
