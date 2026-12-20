"""Build a project-local Live Instrument Rack from a selected Serum 2 preset."""

import gzip
import hashlib
import re
import struct
from pathlib import Path
import xml.etree.ElementTree as E
import anyio
from listening import require
from bridge import check_copy
import favorites

# Only the empty shell is retained. Reject a different layout or device chain.
TEMPLATE = Path(
    "C:/ProgramData/Ableton/Live 12 Suite/Resources/Core Library/Racks/Instrument Racks/Bass/808 BNYX Stopper.adg"
)
SHELL_HASH = "af6fbfccd4034254305918a1cee6017103d97e63a3a2f312067c6b7bb9ed642e"
UID = "56534558-6673-5073-6572-756d20320000"
FOLDER = "AMLL Racks"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def make_rack(src, source_hash):
    import serum2_preset_loader as L

    require(TEMPLATE.is_file(), "Missing Suite Core Library template. Use editor=True.")
    data = TEMPLATE.read_bytes()
    require(
        sha(data) == SHELL_HASH, "Unsupported Core Library layout. Use editor=True."
    )
    require(src.stat().st_size <= 16 * 1024**2, "Large preset. Use editor=True.")
    patch = src.read_bytes()
    require(sha(patch) == source_hash, "Preset changed")
    meta, tree = L.decode_preset_bytes(patch)
    require(
        meta.get("fileType") == "SerumPreset" and meta.get("product") == "Serum2",
        "Expected a native Serum 2 preset",
    )
    return vst_rack(
        data,
        src.stem,
        UID,
        L.build_processor_state(tree, keep_mpe=True),
        L.build_controller_state(tree, src, header=meta),
    )


def vst_rack(data, title, uid_hex, processor, controller, *, effect=False):
    r = E.fromstring(gzip.decompress(data))
    g = r[0]
    rack = g.find(
        "./Device/AudioEffectGroupDevice"
        if effect
        else "./Device/InstrumentGroupDevice"
    )
    br = g.find("BranchPresets")[0]
    rack.find("Annotation").set("Value", "")
    g.find("PresetRef").clear()
    rack.find("LastPresetRef").clear()
    rack.find("SourceContext").clear()
    rack.find("UserName").set("Value", title)
    rack.find("AreDevicesVisible").set("Value", "true")
    rack.find("MacroVariations").clear()
    for i in range(16):
        rack.find(f"MacroControls.{i}/Manual").set("Value", "0")
        for k in ("MacroDisplayNames", "MacroAnnotations"):
            rack.find(f"{k}.{i}").set("Value", "")
        rack.find(f"MacroDefaults.{i}").set("Value", "0")
    br.find("Name").set("Value", title)
    devices = br.find("DevicePresets")
    devices.clear()
    if effect:
        for parent in r.findall(".//KeyMidi/.."):
            for mapping in parent.findall("KeyMidi"):
                parent.remove(mapping)
    plugin = E.SubElement(devices, "Vst3Preset", Id="0")

    def field(node, name, value):
        return E.SubElement(node, name, Value=str(value))

    field(plugin, "OverwriteProtectionNumber", 3076)
    field(plugin, "MpeEnabled", 0 if effect else 1)
    mpe = E.SubElement(plugin, "MpeSettings")
    field(mpe, "ZoneType", 0)
    field(mpe, "FirstNoteChannel", 1)
    field(mpe, "LastNoteChannel", 15)
    E.SubElement(plugin, "ParameterSettings")
    field(plugin, "IsOn", "true")
    field(plugin, "PowerMacroControlIndex", -1)
    rng = E.SubElement(plugin, "PowerMacroMappingRange")
    field(rng, "Min", 64)
    field(rng, "Max", 127)
    field(plugin, "IsFolded", "false")
    field(plugin, "StoredAllParameters", "false" if effect else "true")
    for k in (
        "DeviceLomId",
        "DeviceViewLomId",
        "IsOnLomId",
        "ParametersListWrapperLomId",
    ):
        field(plugin, k, 0)
    uid = E.SubElement(plugin, "Uid")
    for i, v in enumerate(
        struct.unpack(">4i", bytes.fromhex(uid_hex.replace("-", "")))
    ):
        field(uid, f"Fields.{i}", v)
    field(plugin, "DeviceType", 2 if effect else 1)
    E.SubElement(plugin, "ProcessorState").text = processor.hex().upper()
    E.SubElement(plugin, "ControllerState").text = controller.hex().upper()
    field(plugin, "Name", title)
    E.SubElement(plugin, "PresetRef")
    E.indent(r)
    raw = E.tostring(r, encoding="utf-8", xml_declaration=True)
    require(
        not any(x.get("Value") for x in r.iter("Path"))
        and len(list(r.iter("Vst3Preset"))) == 1,
        "Unexpected rack references",
    )
    return gzip.compress(raw, mtime=0)


def write_rack(parent, name, data):
    directory = parent / FOLDER
    require(directory.resolve() == directory, "Linked preset directory")
    directory.mkdir(exist_ok=True)
    title = re.sub(r"[^a-zA-Z0-9 -]", "", name)[:38].strip()
    filename = f"AMLL{sha(data)[:16]} {title or 'Serum'}.adg"
    dest = directory / filename
    require(dest.resolve() == dest, "Linked rack path")
    if not dest.exists():
        require(
            sum(f.stat().st_size for f in directory.glob("*.adg")) + len(data)
            <= 128 * 1024**2,
            "Rack budget reached",
        )
        with dest.open("xb") as f:
            f.write(data)
    require(
        dest.stat().st_nlink == 1 and dest.read_bytes() == data,
        "Changed rack. Refusing to overwrite.",
    )
    return dest


async def find(b, path):
    # Live's file index updates asynchronously. Avoid fuzzy or global matches.
    for _ in range(12):
        result = await b.tool(
            "browser_search",
            category="current_project",
            query=path.name.split()[0],
            max_results=20,
        )
        rows = [
            r
            for r in result["results"]
            if r["kind"] == "preset"
            and r["name"] == path.name
            and r["path"] == f"Current Project/{path.parent.name}/{path.name}"
        ]
        if len(rows) == 1 and type(rows[0]["id"]) is int:
            return rows[0]["id"]
        require(len(rows) < 2, "Ambiguous project rack")
        await anyio.sleep(0.25)
    raise RuntimeError("Live has not indexed this rack. Retry or use editor=True.")


async def prepare(b, src, entry):
    info = favorites.index(favorites.database()).get("device:vst3:instr:" + UID)
    require(
        info == ("Serum 2", "Xfer Records", True), "Expected installed Serum 2 VST3"
    )
    data = make_rack(src, entry["sha256"])
    check_copy(b.song(), b.expected)
    path = write_rack(b.expected.parent, entry["name"], data)
    await find(b, path)
    return dict(entry, rack=path.name, rack_sha256=sha(data))


async def resolve(b, entry):
    path = b.expected.parent / FOLDER / entry["rack"]
    if entry["rack"].startswith("GS"):
        path = b.expected.parent / "Glass Steps Racks" / entry["rack"]
    require(
        path.resolve() == path
        and path.stat().st_nlink == 1
        and sha(path.read_bytes()) == entry["rack_sha256"],
        "Rack changed",
    )
    return await find(b, path)


def verify(b, rack, entry):
    require(
        rack["class_name"] == "InstrumentGroupDevice"
        and rack["name"] == Path(entry["rack"]).stem,
        "Unexpected instrument rack",
    )
    chain = b.get(f"id {rack['$id']} chains", "name")
    require(
        len(chain) == 1 and chain[0]["name"] == entry["name"], "Unexpected preset chain"
    )
    device = b.get(f"id {chain[0]['$id']} devices", "class_name name is_active")
    require(
        len(device) == 1
        and device[0]["name"] == "Serum 2"
        and device[0]["class_name"] == "PluginDevice"
        and device[0]["is_active"] is True,
        "Expected active Serum 2",
    )
    return device[0]["$id"]
