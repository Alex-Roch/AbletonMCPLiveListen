import asyncio
from unittest.mock import AsyncMock
import pytest
import companion as api
from demo import simulated
import presets


def test_manual(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RUNS", tmp_path / "runs")
    with simulated(tmp_path / "sim") as (b, sim):
        monkeypatch.setattr(api, "live", lambda: b)
        src = b.expected
        dest = src.with_name("My copy.als")
        dest.write_bytes(src.read_bytes() + b"x")

        def register():
            return asyncio.run(api.register_copy(str(src), str(dest)))

        with pytest.raises(RuntimeError, match="Wrong live_set"):
            register()
        sim.song.file_path = str(dest)
        with pytest.raises(RuntimeError, match="identical"):
            register()
        dest.write_bytes(src.read_bytes())
        token = register()["session"]
        dest.write_bytes(b"new song state")
        assert asyncio.run(api.remix_status())["session"] == token
        with pytest.raises(RuntimeError, match="registered"):
            register()
        sim.song.file_path = str(src)
        assert asyncio.run(api.remix_status())["protected"]
        with pytest.raises(RuntimeError):
            asyncio.run(api.register_copy(str(dest), str(src)))
        sim.song.file_path = str(dest)
        src.write_bytes(b"changed")
        assert asyncio.run(api.remix_status())["protected"]


def test_serum(tmp_path, monkeypatch):
    root = tmp_path / "Factory"
    root.mkdir()
    monkeypatch.setattr(presets, "ROOT", root)
    f = root / "Soft.SerumPreset"
    header = b'{"tags":["Pluck","MPE"]}'
    f.write_bytes(b"XferJson\x00" + len(header).to_bytes(8, "little") + header)
    assert asyncio.run(presets.search(None, "serum", "", tag="mpe"))
    assert not asyncio.run(presets.search(None, "serum", "", tag="pad"))
    (row,) = asyncio.run(presets.search(None, "serum", "soft"))
    info = presets.serum_info(row["key"])
    presets.verify_selection(info, "Soft")
    with pytest.raises(RuntimeError):
        presets.verify_selection(info, "Init")
    f.write_bytes(f.read_bytes() + b"x")
    with pytest.raises(RuntimeError):
        presets.verify_selection(info, "Soft")
    with pytest.raises(RuntimeError):
        presets.serum_path(str(f))
    with pytest.raises(RuntimeError):
        presets.serum_path("../Factory/Soft.SerumPreset")


def test_live_lookup():
    b = AsyncMock()
    row = dict(
        id=7,
        name="Plink.adg",
        source="Core",
        uri="sounds#1",
        path="Sounds/Plink.adg",
        kind="preset",
    )
    b.tool.return_value = dict(results=[row, dict(row, id=8, uri="sounds#2")])
    assert len(asyncio.run(presets.search(b, "live", "plink"))) == 2
    assert asyncio.run(presets.exact(b, "Plink.adg", "sounds#2"))[1] == 8
    with pytest.raises(RuntimeError):
        asyncio.run(presets.exact(b, "Plink.adg", "sounds#3"))
    b.tool.return_value["results"].append(dict(row, id=9))
    with pytest.raises(RuntimeError):
        asyncio.run(presets.exact(b, "Plink.adg", "sounds#1"))
