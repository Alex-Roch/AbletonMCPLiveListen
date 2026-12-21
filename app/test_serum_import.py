"""Synthetic external media, parallel and split FX destinations."""

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import test_serum_design as base
import serum_design as sd
import serum_import as si
import serum_assets as sa
import serum_modules as sm

bridge = base.bridge


def media(b, ext="aiff", rate=48000):
    for folder in ("Samples", "Multisamples"):
        (b.folder / folder).mkdir(exist_ok=True)
    path = b.folder / f"Voice.{ext}"
    x = np.arange(rate) * 2 * np.pi * 440 / rate
    sf.write(
        path,
        np.column_stack((0.6 * np.sin(x), 0.3 * np.sin(x) + 0.15 * np.sin(3 * x))),
        rate,
        format="AIFF" if ext == "aif" else None,
    )
    return path


@pytest.mark.parametrize("ext", ["wav", "aif", "aiff", "flac", "ogg", "mp3"])
def test_formats(bridge, ext):
    path = media(bridge, ext)
    original = path.read_bytes()
    result = si.ingest(
        bridge, str(path), "Voice", "sample", in_seconds=0.125, out_seconds=0.25
    )
    assert result["source"]["frames"] == [6000, 12000]
    data, rate = sf.read(result["path"])
    assert rate == 48000 and data.shape == (6000, 2)
    assert path.read_bytes() == original
    assert result["modules"]["engines"]["a"]["kind"] == "sample"
    assert result == si.ingest(
        bridge, str(path), "Voice", "sample", in_seconds=0.125, out_seconds=0.25
    )


@pytest.mark.parametrize("kind", ["sample", "spectral", "granular"])
def test_trim_and_recall(bridge, kind):
    src = media(bridge, rate=8000)
    info = si.ingest(bridge, str(src), "Voice", kind, oscillator="b", out_seconds=0.02)
    assert (
        info["conversion"]["rate"] == 48000 and info["conversion"]["pad_frames"] == 1088
    )
    z = sd.design(
        bridge,
        "Voice",
        "short",
        dict(osc_b_on=1),
        modules=sm.Modules(**info["modules"]),
    )
    assert (
        sd.profile(bridge, z["key"], modules=True)["modules"]["engines"]["b"]["kind"]
        == kind
    )
    Path(info["path"]).write_bytes(src.read_bytes())
    with pytest.raises(RuntimeError):
        sm.verify_tables(bridge, z)
    with pytest.raises(RuntimeError):
        si.ingest(bridge, str(src), "Voice", kind, out_seconds=0.02)


@pytest.mark.parametrize(
    "kw",
    [
        {"out_seconds": 1.1},
        {"in_seconds": 0.4, "out_seconds": 0.3},
        {"method": "cycles", "cycles": 79},
        {"root_note": 128},
        {"cycles": 0},
        {"in_seconds": float("nan")},
    ],
)
def test_bad_selection(bridge, kw):
    with pytest.raises(RuntimeError):
        si.ingest(bridge, str(media(bridge)), "Voice", "wavetable", **kw)
    assert not (bridge.folder / "Tables/AMLL").exists()


def test_wavetable(bridge):
    path = media(bridge)
    info = si.ingest(bridge, str(path), "Table", "wavetable", root_note=69, cycles=8)
    data, _ = sf.read(info["path"])
    assert data.size == 2048 * 8
    fft = abs(np.fft.rfft(data.reshape(8, -1)))
    assert (fft.argmax(axis=1) == 1).all()
    assert np.allclose(fft[:, 3] / fft[:, 1], 1 / 6, atol=0.005)
    z = si.ingest(
        bridge,
        str(path),
        "Single",
        "wavetable",
        cycles=1,
        method="cycles",
        out_seconds=1 / 440,
    )
    assert sm.table_info(z["key"])["cycles"] == 1
    assert z["modules"]["tables"]["a"] == z["key"]


def test_map(bridge):
    src = media(bridge)
    low = si.ingest(bridge, str(src), "Low", "sample", out_seconds=0.6)
    z = si.ingest(
        bridge,
        str(src),
        "Pair",
        "multisample",
        root_note=65,
        additional_zones={low["key"]: 55},
    )
    t, _ = sa.multisample(z["key"])
    assert "lokey=61 hikey=127 pitch_keycenter=65" in t["embedded_sfz"]
    assert len(t["files"]) == 2
    entry = sd.design(bridge, "Multi", "test", {}, modules=sm.Modules(**z["modules"]))
    assert (
        sd.profile(bridge, entry["key"], modules=True)["modules"]["engines"]["a"][
            "files"
        ]
        == 2
    )
    p = Path(z["path"])
    p.write_text("bad map")
    with pytest.raises(RuntimeError):
        sm.verify_tables(bridge, entry)
    with pytest.raises(RuntimeError):
        sa.multisample("../pair.sfz")


def test_parallel_split(bridge):
    d = dict(kind="delay", params=dict(seconds=0.25, wet=0))
    split = dict(mode="lh", hz=[900], branches=[[], [d]])
    layout = dict(
        effects=[d],
        buses=[
            dict(bus=1, sends=dict(a=55), effects=[d]),
            dict(bus=2, sends=dict(b=50), split=split),
        ],
    )
    routes = [
        dict(source="lfo1", amount=20, target=k)
        for k in ("fx1_wet", "bus1_fx1_feedback", "bus2_fx2_wet")
    ]
    z = sd.design(
        bridge, "Racks", "test", {}, modules=sm.Modules(**layout, matrix=routes)
    )
    _, _, tree = sd.source(bridge.folder, z["key"], sd.version())
    assert [tree[f"ModSlot{i}"]["destModuleID"] for i in range(3)] == [0, 100, 201]
    assert tree["ModSlot1"]["destModuleParamID"] == 9
    report = sd.profile(bridge, z["key"], modules=True)
    assert all(r["target"] in report["guide"]["targets"] for r in routes)
    assert report["modules"]["matrix"]["3"]["target"] == "bus2_fx2_wet"
    with pytest.raises(RuntimeError):
        sm.apply(tree, sm.Modules(matrix=[dict(routes[0], target="bus2_fx1_wet")]))
    with pytest.raises(RuntimeError):
        sm.apply(tree, sm.Modules(buses=[dict(bus=1, sends=dict(a=0), replace=True)]))
    sm.apply(
        tree,
        sm.Modules(
            remove_routes=[2], buses=[dict(bus=1, sends=dict(a=0), replace=True)]
        ),
    )
    assert sm.describe(tree)["matrix"]["3"]["target"] == "bus2_fx2_wet"
