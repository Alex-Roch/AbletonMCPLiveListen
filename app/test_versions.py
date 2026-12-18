"""Saved-version boundaries without a running Live instance."""

import gzip
import asyncio
from pathlib import Path
import xml.etree.ElementTree as ET
from types import SimpleNamespace
import pytest

import companion as api
import envelopes as env
import versions
from listening import Range, save


def fixture(existing=True):
    lane = """<AutomationEnvelope Id="7"><EnvelopeTarget><PointeeId Value="33" /></EnvelopeTarget>
    <Automation><Events><FloatEvent Id="1" Time="-63072000" Value="1" />
    <FloatEvent Id="2" Time="2" Value="1" />
    <FloatEvent Id="3" Time="6" Value="0.25" />
    <FloatEvent Id="4" Time="10" Value="1" /></Events></Automation></AutomationEnvelope>"""
    box = "<Envelopes>" + lane + "</Envelopes>" if existing else "<Envelopes />"
    return (
        """<Ableton Creator="Ableton Live 12.4"><LiveSet><Tracks><MidiTrack>
    <AutomationEnvelopes>"""
        + box
        + """</AutomationEnvelopes>
    <DeviceChain><DeviceChain><Devices><StereoGain>
    <Gain><Manual Value="1"/><AutomationTarget Id="33" /></Gain>
    <Balance><Manual Value="0"/><AutomationTarget Id="34" /></Balance>
    </StereoGain></Devices></DeviceChain></DeviceChain>
    <Opaque Preserve="This    formatting!" /></MidiTrack></Tracks></LiveSet></Ableton>"""
    ).encode()


def spec(y=0.625):
    return dict(
        track=0,
        device=0,
        name="Output",
        points=[
            dict(time=0, value=y),
            dict(time=1.125, value=0.1),
            dict(time=4, value=y),
        ],
    )


@pytest.mark.parametrize("existing", [False, True])
def test_beat_positions_and_boundaries(existing):
    data = fixture(existing)
    root = ET.fromstring(data)
    changed, _ = env.patch(data, root, spec(0.625 if existing else 1), Range(2, 1, 120))
    assert b'<Opaque Preserve="This    formatting!" />' in changed
    assert env.lane_hash(root) == env.lane_hash(ET.fromstring(data))
    _, lane, _ = env.lookup(*env.locate(ET.fromstring(changed), 0, 0), "Output")
    nodes = env.events(lane)
    beats = [float(e.get("Time")) for e in nodes]
    assert beats == (
        [-63072000, 2, 4, 5.125, 8, 10] if existing else [-63072000, 4, 5.125, 8]
    )
    assert len(set(n.get("Id") for n in nodes)) == len(nodes)


def test_other_lane_unchanged():
    data = fixture()
    root = ET.fromstring(data)
    edit = dict(spec(0), name="Balance")
    out, _ = env.patch(data, root, edit, Range(2, 1, 120))
    updated = ET.fromstring(out)
    assert ET.tostring(updated.find(".//AutomationEnvelope")) == ET.tostring(
        root.find(".//AutomationEnvelope")
    )
    assert len(updated.findall(".//AutomationEnvelope")) == 2


@pytest.mark.parametrize(
    "field,value",
    [("time", 4), ("time", 0.00001), ("value", 1.1), ("value", float("nan"))],
)
def test_bad_breakpoints(field, value):
    data = fixture()
    edit = spec()
    edit["points"][1][field] = value
    with pytest.raises(RuntimeError):
        env.patch(data, ET.fromstring(data), edit, Range(2, 1, 120))


def test_reject_boundary_and_curves():
    data = fixture()
    with pytest.raises(RuntimeError, match="edges"):
        env.patch(data, ET.fromstring(data), spec(1), Range(2, 1, 120))
    curved = data.replace(b'Id="3"', b'Id="3" CurveControl1X="0.1"')
    with pytest.raises(RuntimeError, match="linear"):
        env.patch(curved, ET.fromstring(curved), spec(), Range(2, 1, 120))


def test_versions_are_scoped(tmp_path):
    token = "a" * 32
    folder = tmp_path / "evidence"
    folder.mkdir()
    b = SimpleNamespace(folder=folder)
    base = tmp_path / "base.als"
    base.write_bytes(gzip.compress(fixture()))
    version = versions.candidate(tmp_path, token)
    version.write_bytes(gzip.compress(fixture(False)))
    save(
        versions.file(b, token, "stage"),
        dict(version=str(version), version_sha=versions.sha(version)),
    )
    assert api.pending(b) == [token]
    assert versions.recognize(folder, base, version) == version
    version.write_bytes(b"changed")
    with pytest.raises(RuntimeError):
        versions.recognize(folder, base, version)
    save(versions.file(b, token, "decision"), dict(decision="revert"))
    assert api.pending(b) == []
    with pytest.raises(RuntimeError):
        versions.recognize(folder, base, version)


def test_stage_compare_return_and_verify(tmp_path, monkeypatch):
    class Fake:
        def song(self):
            return dict(tempo=120, signature_numerator=4, signature_denominator=4)

        def fingerprint(self):
            return "stable"

        async def capture(self, *args, **kwargs):
            if self.observe_lane:
                self.observe_lane[1].extend([[4, 0.625], [5, 0.1], [7, 0.5]])
            return dict(directory=str(tmp_path))

    b = Fake()
    b.folder = tmp_path / "evidence"
    b.folder.mkdir()
    base = tmp_path / "base.als"
    original = gzip.compress(fixture())
    base.write_bytes(original)
    b.expected = base
    b.observe_lane = None

    def control(b, edit):
        _, tree = env.read(b.expected)
        _, _, meta = env.lookup(*env.locate(tree, 0, 0), "Output")
        return meta, {"$id": 123, "value": 1}

    monkeypatch.setattr(versions, "control", control)
    monkeypatch.setattr(versions, "compare", lambda *a, **k: {"lag_frames": 0})
    result = asyncio.run(versions.stage(b, spec(), 2, 1, "test", versions.sha(base)))
    token = result["ticket"]
    assert api.pending(b) == [token] and base.read_bytes() == original
    with pytest.raises(RuntimeError):
        asyncio.run(versions.audition(b, token))
    b.expected = Path(result["open_in_live"])
    pair = asyncio.run(versions.audition(b, token))
    assert pair["stored_timing"]["max_error_ms"] == 0
    assert b.observe_lane is None
    assert not versions.finish(b, token, "revert", "test", "test")["complete"]
    b.expected = base
    base.write_bytes(original + b"human change")
    with pytest.raises(RuntimeError, match="checkpoint changed"):
        versions.finish(b, token, "revert", "test", "test")
    base.write_bytes(original)
    verified = versions.finish(b, token, "revert", "test", "test")
    assert verified["rollback"]["all_saved_envelopes"] and api.pending(b) == []
