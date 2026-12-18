"""Synthetic controls have no vendor dependencies."""

import asyncio
from contextlib import closing
import gzip
import sqlite3
from types import SimpleNamespace
import xml.etree.ElementTree as ET
import pytest

import companion as api
import envelopes as env
import favorites
from listening import Range
from test_versions import fixture, spec
import versions


def plugin(kind="Vst3PluginInfo"):
    return f"""<PluginDevice><PluginDesc><{kind}><Name Value="Unknown"/>
    <IsPlaceholderDevice Value="false"/><State>Opaque   state</State></{kind}></PluginDesc>
    <ParameterList><PluginFloatParameter Id="2"><ParameterName Value="Spread"/>
    <ParameterId Value="1964981368"/><VisualIndex Value="0"/>
    <ParameterValue><Manual Value="0"/><AutomationTarget Id="125"/></ParameterValue>
    <LastUserRange><First Value="-1"/><Last Value="1"/></LastUserRange>
    <LastInternalRange><First Value="0"/><Last Value="1"/></LastInternalRange>
    </PluginFloatParameter><PluginFloatParameter Id="3"><ParameterName Value=""/>
    <ParameterId Value="-1"/></PluginFloatParameter></ParameterList></PluginDevice>"""


def saved(device):
    return (
        fixture()
        .replace(b"<MidiTrack>", b'<MidiTrack><Name><EffectiveName Value="T"/></Name>')
        .replace(b"<Devices>", b"<Devices>" + device.encode())
    )


@pytest.mark.parametrize("kind", ["Vst3PluginInfo", "VstPluginInfo"])
def test_unfamiliar_device(kind):
    data = saved(plugin(kind))
    tree = ET.fromstring(data)
    out, meta = env.patch(data, tree, dict(spec(0), name="Spread"), Range(2, 1, 120))
    assert meta["plugin_id"] == "1964981368" and meta["target"] == "125"
    assert plugin(kind).encode() in out and b'PointeeId Value="125"' in out
    old = ET.tostring(tree.find(".//AutomationEnvelope"))
    assert old == ET.tostring(ET.fromstring(out).find(".//AutomationEnvelope"))


@pytest.mark.parametrize(
    "old,new",
    [
        ('Value=""', 'Value="Spread"'),
        ('Value="1964981368"', 'Value="-1"'),
        ('Value="false"', 'Value="true"'),
        ('Value="-1"', 'Value="nan"'),
        ('Id="125"', 'Id="33"'),
        ('Value="Spread"', 'Value="Other"'),
    ],
)
def test_unsafe_slot(old, new):
    tree = ET.fromstring(saved(plugin().replace(old, new)))
    with pytest.raises(RuntimeError):
        env.lookup(*env.locate(tree, 0, 0), "Spread")


def test_renamed_macro():
    data = saved(
        '<AudioEffectGroupDevice><MacroControls.7><Manual Value="0"/><AutomationTarget Id="888"/></MacroControls.7></AudioEffectGroupDevice>'
    )
    tree = ET.fromstring(data)
    edit = dict(spec(0), name="Air", original="Macro 8")
    _, meta = env.patch(data, tree, edit, Range(2, 1, 120))
    assert meta["high"] == 127 and meta["target"] == "888"
    with pytest.raises(RuntimeError):
        env.lookup(*env.locate(tree, 0, 0), "Air", "Macro 17")


def test_discovery_refuses_stale_or_ambiguous(tmp_path, monkeypatch):
    b = SimpleNamespace(expected=tmp_path / "test.als")
    b.expected.write_bytes(gzip.compress(saved(plugin())))
    p = dict(
        index=1,
        name="Spread",
        min=0,
        max=1,
        is_quantized=False,
        automation_state=0,
        is_enabled=True,
    )
    info = dict(
        device=dict(class_name="PluginDevice", class_display_name="Unknown"),
        track=dict(name="T"),
        parameters=[p],
    )
    monkeypatch.setattr(versions, "parameters", lambda *a: info)
    assert len(versions.targets(b, 0, 0)["controls"]) == 1
    for field, value in [
        ("is_enabled", False),
        ("automation_state", 2),
        ("is_quantized", True),
        ("max", 2),
    ]:
        with monkeypatch.context() as m:
            m.setitem(p, field, value)
            assert versions.targets(b, 0, 0)["blocked"]
    info["parameters"].append(dict(p, index=2))
    assert not versions.targets(b, 0, 0)["controls"]
    info["parameters"].pop()
    info["device"]["class_display_name"] = "Another plug-in"
    assert not versions.targets(b, 0, 0)["controls"]


def test_scale_read_only(monkeypatch):
    p = dict(name="Depth", min=-1, max=1, is_quantized=False)
    p["$id"] = 45

    def command(cmd, args):
        assert (
            cmd == "lom_call"
            and args["method"] == "str_for_value"
            and args["path"] == "id 45"
        )
        return dict(result=str(args["args"][0]))

    monkeypatch.setattr(
        api,
        "live",
        lambda: SimpleNamespace(client=SimpleNamespace(send_command=command)),
    )
    monkeypatch.setattr(api.edits, "parameters", lambda *a: dict(parameters=[p]))
    scale = asyncio.run(api.parameter_scale(1, 1, 0, "Depth"))["scale"]
    assert [s["value"] for s in scale] == [-1, -0.5, 0, 0.5, 1]
    for fractions in ([], [1.1], [0] * 17, [float("nan")]):
        with pytest.raises(RuntimeError):
            asyncio.run(api.parameter_scale(1, 1, 0, "Depth", fractions))


def test_motion_must_be_in_the_window():
    prior = dict(automated=False, plugin_id="123")
    tx = dict(start=4, edit=spec(), prior=prior, source_control=dict(value=0.5))
    versions.check_motion([(1, 0.5), (4, 0.5), (6, 0.75)], tx)
    for samples in [
        [(1, 0.5), (4, 0.5), (6, 0.5), (9, 1)],
        [(1, 0), (4, 0.5), (6, 0.75)],
    ]:
        with pytest.raises(RuntimeError):
            versions.check_motion(samples, tx)
    with pytest.raises(RuntimeError):
        versions.check_identity(dict(automated=True, plugin_id="99"), prior)


def test_collections(tmp_path):
    db = tmp_path / "plugins.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("create table plugins(dev_identifier,name,vendor,enabled)")
        conn.execute(
            "insert into plugins values ('device:vst3:audiofx:ABC','Space','V',1)"
        )
        conn.commit()
    before = db.read_bytes()
    (tmp_path / "test.xmp").write_text("""<root xmlns="test">
    <a><deviceId>device:vst3:audiofx:abc</deviceId><colors><Bag><li>1</li></Bag></colors></a>
    <b><filePath>Devices/Audio Effects/Multiband Dynamics/OTT.adv</filePath><colors><Bag><li>1</li></Bag></colors></b>
    <c><deviceId>device:vst:instr:123?n=Old%20Keys</deviceId><colors><Bag><li>4</li></Bag></colors></c>
    <d><filePath>private.wav</filePath><colors><Bag><li>1</li></Bag></colors></d></root>""")
    out = favorites.catalog(1, tmp_path, db)["items"]
    assert [i["name"] for i in out] == ["OTT", "Space"]
    assert out[0]["device"] == "Multiband Dynamics" and out[1]["index_enabled"]
    assert favorites.catalog(4, tmp_path, db)["items"][0]["name"] == "Old Keys"
    assert db.read_bytes() == before
    assert favorites.catalog(1, tmp_path, tmp_path / "missing.db")["warnings"]
    assert not (tmp_path / "missing.db").exists()
