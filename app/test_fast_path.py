import gzip
import asyncio
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, Mock
import pytest
import companion as api
import serum_rack as rack
import listening


def test_rack_file_immutable(tmp_path):
    name = "../../Factory/Pluck"
    dest = rack.write_rack(tmp_path, name, b"rack")
    assert dest.parent == tmp_path / rack.FOLDER
    assert dest == rack.write_rack(tmp_path, name, b"rack")
    dest.write_bytes(b"user change")
    with pytest.raises(RuntimeError):
        rack.write_rack(tmp_path, name, b"rack")
    assert dest.read_bytes() == b"user change"


def test_scoped_search(tmp_path):
    path = rack.write_rack(tmp_path, "Pluck", b"rack")
    good = dict(
        id=3,
        kind="preset",
        name=path.name,
        path=f"Current Project/{rack.FOLDER}/{path.name}",
    )
    b = Mock()
    b.tool = AsyncMock(
        return_value=dict(
            results=[dict(good, id=2, path="Current Project/" + path.name), good]
        )
    )
    assert asyncio.run(rack.find(b, path)) == 3
    b.tool.return_value = dict(results=[good, good])
    with pytest.raises(RuntimeError, match="Ambiguous"):
        asyncio.run(rack.find(b, path))


def test_rack_verification():
    b = Mock()
    expected = {"$id": 1, "class_name": "InstrumentGroupDevice", "name": "A"}
    entry = dict(name="Pluck", rack="A.adg")
    chain = [{"$id": 3, "name": "Pluck"}]
    synth = {
        "$id": 5,
        "class_name": "PluginDevice",
        "is_active": True,
        "name": "Serum 2",
    }
    b.get.side_effect = [chain, [synth], chain, [dict(synth, is_active=False)]]
    assert rack.verify(b, expected, entry) == 5
    with pytest.raises(RuntimeError):
        rack.verify(b, expected, entry)


def test_local_factory_conversion():
    src = api.presets.ROOT / "Factory/Pluck/PL - Droplet Vibes.SerumPreset"
    if not src.exists() or not rack.TEMPLATE.exists():
        pytest.skip("Live Suite and local Serum 2 library required")
    checksum = api.checksum(src)
    content = rack.make_rack(src, checksum)
    root = ET.fromstring(gzip.decompress(content))
    assert len(root.findall(".//DevicePresets/*")) == 1
    assert not root.findall(".//OriginalSimpler")
    for part in ("ProcessorState", "ControllerState"):
        assert bytes.fromhex(root.find(".//Vst3Preset/" + part).text).startswith(
            b"XferJson"
        )
    assert api.checksum(src) == checksum
    with pytest.raises(RuntimeError, match="changed"):
        rack.make_rack(src, "invalid")


def test_duration_gate_retries_locked_and_short(tmp_path, monkeypatch):
    path = tmp_path / "file.wav"
    path.write_bytes(b"fixture")
    monkeypatch.setattr(listening.time, "sleep", lambda _: None)
    complete = Mock(frames=96000, duration=2)
    read = Mock(
        side_effect=[OSError("busy"), Mock(frames=2, duration=0.0001), complete]
    )
    monkeypatch.setattr(listening.sf, "info", read)
    assert listening.ready(path, expected_seconds=2) == complete
    assert read.call_count == 3
