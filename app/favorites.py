"""Read the local Live 12 collection index. Never load or change a favorite."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs
import xml.etree.ElementTree as ET

from listening import require


def library():
    if override := os.getenv("AMLL_LIBRARY") or os.getenv("GLASS_STEPS_LIBRARY"):
        return Path(override)
    cfg = (
        Path(os.getenv("APPDATA", Path.home() / "AppData/Roaming"))
        / "Ableton/Live 12.4/Preferences/Library.cfg"
    )
    if cfg.exists():
        node = ET.parse(cfg).find(".//UserLibrary/LibraryProject")
        if (
            node is not None
            and node.find("ProjectPath") is not None
            and node.find("ProjectName") is not None
        ):
            return Path(node.find("ProjectPath").get("Value")) / node.find(
                "ProjectName"
            ).get("Value")
    return Path.home() / "Documents/Ableton/User Library"


def index(db):
    # Read the last checkpoint only. No locks, WAL writes or rescans.
    with closing(
        sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as conn:
        conn.execute("pragma trusted_schema=off")
        return {
            key.casefold(): (name, vendor, bool(enabled))
            for key, name, vendor, enabled in conn.execute(
                "SELECT dev_identifier,name,vendor,enabled FROM plugins"
            )
            if key and name
        }


def database():
    db = (
        Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData/Local"))
        / "Ableton/Live Database/Live-plugins-1.db"
    )
    if not db.is_file():
        db = Path.home() / "AppData/Local/Ableton/Live Database/Live-plugins-1.db"
    return db


def catalog(color=1, folder=None, db=None):
    require(1 <= color <= 7, "Choose a Live collection color from 1 to 7")
    if folder is None:
        folder = library() / "Ableton Folder Info/12"
    if db is None:
        db = database()
    warnings = []
    try:
        plugins = index(db)
    except (sqlite3.Error, OSError):
        plugins = {}
        warnings.append("Plug-in index unavailable. Check Live's browser.")
    if not folder.is_dir():
        warnings.append("No collection metadata. Check AMLL_LIBRARY.")
    items = {}
    for path in folder.glob("*.xmp"):
        try:
            if path.stat().st_size > 16 * 1024**2:
                warnings.append("Skipped large collection file")
                continue
            tree = ET.parse(path)
        except (ET.ParseError, OSError):
            warnings.append("Skipped unreadable collection file")
            continue
        for entry in tree.iter():
            colors = entry.find("{*}colors")
            if colors is None or str(color) not in [
                li.text for li in colors.findall(".//{*}li")
            ]:
                continue
            key = entry.findtext("{*}deviceId", "")
            filename = Path(entry.findtext("{*}filePath", ""))
            if key.startswith(("device:vst:", "device:vst3:")):
                fallback = parse_qs(key.partition("?")[2]).get(
                    "n", ["Unresolved plug-in"]
                )[0]
                name, vendor, enabled = plugins.get(
                    key.casefold(), (fallback, None, None)
                )
                items[key] = dict(
                    name=name,
                    kind="VST3" if key.startswith("device:vst3:") else "VST2",
                    vendor=vendor,
                    index_enabled=enabled,
                )
            elif filename.suffix.lower() == ".adv":
                items[str(filename)] = dict(
                    name=filename.stem, kind="preset", device=filename.parent.name
                )
            elif filename.name and (
                not filename.suffix or filename.suffix.lower() in (".adg", ".amxd")
            ):
                items[str(filename)] = dict(name=filename.stem, kind="device or rack")
    return dict(
        collection=color,
        warnings=warnings,
        items=sorted(items.values(), key=lambda x: x["name"].casefold()),
    )


def discover(b, color):
    result = catalog(color)
    devices = []
    for i, t in enumerate(b.get("live_set tracks", "name")):
        for j, d in enumerate(
            b.get(
                "id " + str(t["$id"]) + " devices", "name class_display_name class_name"
            )
        ):
            devices.append(dict(track=i, device=j, **d))
    for item in result["items"]:
        name = item.get("device", item["name"]).casefold()
        item["candidates"] = [
            dict(track=d["track"], device=d["device"])
            for d in devices
            if name == d["class_display_name"].casefold()
            and (d["class_name"] == "PluginDevice") == item["kind"].startswith("VST")
        ]
    result["hint"] = (
        "Name matches only. Check instance, format and preset. Inspect device_parameters then automation_targets on a saved copy."
    )
    return result
