"""Native round trips on synthetic data. No Xfer assets or running Live needed."""

import asyncio
import gzip
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock
import numpy as np
import pytest
import soundfile as sf
import serum2_preset_loader as loader
import companion as api
from demo import simulated
import edits
import presets
import serum_design as sd


def test_minimal_stdio_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("CommonProgramFiles", raising=False)

    def common(path):
        assert path == "C:/Program Files/Common Files"
        return tmp_path

    monkeypatch.setattr(sd, "Path", common)
    contents = tmp_path / "VST3/Serum2.vst3/Contents"
    (contents / "Resources").mkdir(parents=True)
    (contents / "x86_64-win").mkdir()
    (contents / "x86_64-win/Serum2.vst3").touch()
    info = contents / "Resources/moduleinfo.json"
    row = dict(
        CID=presets.serum_rack.UID.replace("-", "").upper(),
        Name="Serum 2",
        Vendor="Xfer Records",
        Version="2.0.23",
    )
    info.write_text(json.dumps(dict(Classes=[row], Version="2.0.23")))
    assert sd.version() == "2.0.23"
    info.write_text(
        json.dumps(dict(Classes=[dict(row, CID="other")], Version="2.0.23"))
    )
    with pytest.raises(RuntimeError, match="installed"):
        sd.version()


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "version", lambda: "2.0.23")
    tmp_path = tmp_path.resolve()
    library = tmp_path / "Presets"
    library.mkdir()
    monkeypatch.setattr(presets, "ROOT", library)
    table = tmp_path / "Tables" / sd.TABLE
    table.parent.mkdir(parents=True)
    sf.write(table, np.zeros(18432), 44100)
    path = tmp_path / "Test.als"
    path.write_bytes(b"test")
    b = Mock(folder=tmp_path, expected=path)
    b.song.return_value = dict(
        file_path=str(path),
        tempo=120,
        is_playing=False,
        record_mode=False,
        session_record=False,
        back_to_arranger=False,
        punch_in=False,
        punch_out=False,
    )
    return b


def test_roundtrip(bridge):
    b = bridge
    a = sd.design(b, "Test", "long", dict(env1_release=1, osc_a_unison=3, filter1_on=1))
    old = Path(a["path"]).read_bytes()
    z = sd.design(b, "Short", "short", dict(env1_release=0.105), a["key"], a["sha256"])
    assert z == sd.design(
        b, "Short", "short", dict(env1_release=0.105), a["key"], a["sha256"]
    )
    assert z["before"]["env1_release"] == pytest.approx(1)
    p = sd.profile(b, z["key"])
    assert p["values"]["osc_a_unison"] == 3 and p["values"]["env1_release"] == 0.105
    assert (
        p["recipe"]["parent"] == presets.serum_info(a["key"], b.expected.parent)
        and p["timing_ms"]["sixteenth"] == 125
    )
    assert Path(a["path"]).read_bytes() == old
    with pytest.raises(RuntimeError, match="parent"):
        sd.design(b, "Mismatch", "test", dict(master=0.4), a["key"], z["sha256"])
    Path(z["path"]).write_bytes(old)
    with pytest.raises(RuntimeError, match="Edited"):
        sd.profile(b, z["key"])
    with pytest.raises(RuntimeError):
        sd.design(b, "Short", "short", dict(env1_release=0.105), a["key"], a["sha256"])
    assert Path(z["path"]).read_bytes() == old


def test_factory_preservation(bridge):
    h, t = sd.init(sd.version())
    t["Macro0"]["name"] = "TEST"
    t["ModSlot0"] = dict(
        source=[25, 26],
        destModuleTypeString="FXDelay",
        destModuleID=1,
        destModuleParamName="kParamWet",
        plainParams={"kParamAmount": 72.0},
    )
    t["Oscillator0"]["plainParams"] = {"kParamType": "kOsc_Sample"}
    t["unknown"] = {"future": [1, 2, 3]}
    h["tags"] = t["tags"] = ["Sample", "Preview"]
    raw = loader.encode_preset(h, t)
    f = presets.ROOT / "Source.SerumPreset"
    f.write_bytes(raw)
    p = sd.profile(bridge, f.name)
    assert p["macro_targets"] == {
        "macro1": ["FXDelay1.Wet"],
        "macro2": ["via FXDelay1.Wet"],
    }
    assert "osc_a_wt_pos" not in p["values"]
    sha = p["preset"]["sha256"]
    with pytest.raises(ValueError, match="wavetable"):
        sd.design(bridge, "Failure", "test", dict(osc_a_wt_pos=12), f.name, sha)
    z = sd.design(bridge, "Edit", "echo", dict(macro1=40), f.name, sha)
    assert z["warnings"] == []
    hdr, tree = loader.decode_preset_bytes(Path(z["path"]).read_bytes())
    assert hdr["tags"] == ["Sample"] and tree["unknown"] == t["unknown"]
    assert t["ModSlot0"] == tree["ModSlot0"] and f.read_bytes() == raw
    assert sd.get(tree, "macro1") == 40


@pytest.mark.parametrize(
    "k,v",
    [
        ("master", 0.8),
        ("osc_c_octave", 1.2),
        ("osc_b_on", 2),
        ("env1_decay", 33),
        ("filter1_reso", -1),
        ("osc_b_unison", 0),
        ("macro9", 1),
        ("env1_release", float("nan")),
        ("env1_sustain", 1.0),
    ],
)
def test_refused(bridge, k, v):
    with pytest.raises(RuntimeError):
        sd.design(bridge, "Invalid", "test", {k: v})
    assert not (bridge.folder / presets.PATCHES).exists()


def test_protection(bridge, monkeypatch):
    b = bridge
    for title in ("../test", "x:stream", " padded"):
        with pytest.raises(RuntimeError):
            sd.design(b, title, "test", dict(master=0.2))
    for key in ("@project/../Source.SerumPreset", "@project/x.SerumPreset"):
        with pytest.raises(RuntimeError):
            sd.profile(b, key)
    b.song.return_value["record_mode"] = True
    with pytest.raises(RuntimeError, match="record_mode"):
        sd.design(b, "Test", "test", dict(master=0.2))
    monkeypatch.setattr(sd, "version", lambda: "2.9")
    with pytest.raises(RuntimeError, match="validated"):
        sd.design(b, "Test", "test", dict(master=0.2))
    assert not (b.folder / presets.PATCHES).exists()


def test_advice(bridge):
    z = sd.design(
        bridge,
        "Hints",
        "test",
        dict(osc_b_wt_pos=12, macro3=40, osc_a_detune=0.05, filter2_cutoff=0.25),
    )
    assert len(z["warnings"]) == 4


def test_saved_controls(bridge, monkeypatch):
    b = bridge
    monkeypatch.setattr(api.live_files, "clean_window", lambda path: None)
    b.get.return_value = [dict(name="T")]
    z = sd.design(b, "Saved", "test", dict(env1_release=0.1))
    h, t = loader.decode_preset_bytes(Path(z["path"]).read_bytes())
    sd.edit(t, "env1_release", 1.0)
    proc = loader.build_processor_state(t, keep_mpe=True)
    ctrl = loader.build_controller_state(t, Path(z["path"]), header=h)
    uid = "".join(
        f'<Fields.{i} Value="{v}"/>'
        for i, v in enumerate([1448297816, 1718833267, 1701999981, 540147712])
    )
    state = f"<Vst3Preset><Uid>{uid}</Uid><ProcessorState>{proc.hex()}</ProcessorState><ControllerState>{ctrl.hex()}</ControllerState></Vst3Preset>"

    def write(payload):
        b.expected.write_bytes(
            gzip.compress(
                f'<Ableton><LiveSet><Tracks><MidiTrack><Name><EffectiveName Value="T"/></Name>{payload}</MidiTrack></Tracks></LiveSet></Ableton>'.encode()
            )
        )

    write(state)
    changes = sd.profile(b, z["key"], 0)["saved"]["differences"]
    assert changes["env1_release"]["saved"] == pytest.approx(1)
    assert sd.profile(b, None, 0)["values"]["env1_release"] == 1
    write(state * 2)
    with pytest.raises(RuntimeError, match="exactly one"):
        sd.profile(b, None, 0)


def test_history(bridge):
    b = bridge
    spec = dict(serum_build="2.0.23", preset=dict(key="a"), reference=dict(key="ref"))
    data = dict(
        pair=dict(edit=spec, ticket="id"),
        decision="keep",
        heard="shorter",
        confidence="medium",
    )
    (b.folder / "id-decision.json").write_text(json.dumps(data))
    assert sd.history(b.folder, sd.version(), "ref")[0]["heard"] == "shorter"
    assert not sd.history(b.folder, "other") and not sd.history(
        b.folder, sd.version(), "b"
    )


def test_reference_cancellation(tmp_path, monkeypatch):
    with simulated(tmp_path / "sim") as (b, sim):
        baseline = b.fingerprint()
        monkeypatch.setattr(presets, "serum_path", lambda *args: tmp_path)
        monkeypatch.setattr(presets.serum_rack, "prepare", AsyncMock(return_value={}))
        monkeypatch.setattr(
            presets, "load_live", AsyncMock(side_effect=asyncio.CancelledError())
        )
        spec = dict(
            kind="instrument",
            name="test",
            notes=[dict(pitch=62, start_time=0, duration=1, velocity=80)],
            instrument="b",
            preset=dict(source="serum", key="b"),
            reference=dict(name="A", key="a"),
        )
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(edits.audition_edit(b, spec, 1, 1, "compare"))
        assert b.fingerprint() == baseline
