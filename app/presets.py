"""Exact browser selections. Never replace an existing synth's opaque state."""

import hashlib
import json
from pathlib import Path
import anyio
import serum_rack
from listening import require
from bridge import check_copy

ROOT = Path.home() / "Documents/Xfer/Serum 2 Presets/Presets"
SERUM = "query:Plugins#VST3:Xfer%20Records:Serum%202"


def tags(path):
    try:
        with path.open("rb") as f:
            if f.read(9) != b"XferJson\x00":
                return []
            size = int.from_bytes(f.read(8), "little")
            if not 0 < size <= 65536:
                return []
            header = json.loads(f.read(size))
            values = header.get("tags") if isinstance(header, dict) else None
            return (
                [t for t in values if isinstance(t, str) and len(t) <= 60][:32]
                if isinstance(values, list)
                else []
            )
    except (ValueError, OSError, RecursionError):
        return []


def serum_files(query, tag=None):
    require(ROOT.is_dir(), "Serum 2 library missing")
    for path in ROOT.rglob("*.SerumPreset"):
        relative = path.relative_to(ROOT).as_posix()
        if (
            (not query or query.casefold() in relative.casefold())
            and path.is_file()
            and path.resolve() == path
        ):
            labels = tags(path)
            if not tag or any(t.casefold() == tag.casefold() for t in labels):
                yield dict(name=path.stem, key=relative, tags=labels)


async def search(b, source, query, limit=12, tag=None):
    require(
        (not tag or source == "serum")
        and 1 <= len((query + (tag or "")).strip()) <= 120
        and 1 <= limit <= 50,
        "Use a specific search and 1–50 results",
    )
    if source == "live":
        rows = (
            await b.tool(
                "browser_search", category="sounds", query=query, max_results=100
            )
        )["results"]
        return list(
            {
                r["uri"]: dict(
                    name=r["name"], path=r["path"], library=r["source"], key=r["uri"]
                )
                for r in rows
                if r.get("kind") == "preset"
                and r["name"].lower().endswith((".adg", ".adv"))
                and r.get("uri")
            }.values()
        )[:limit]
    require(source == "serum", "Choose live or serum")
    matches = []
    for item in serum_files(query, tag):
        matches.append(item)
        if len(matches) == limit:
            break
    return matches


PROJECT = "@project/"
PATCHES = "AMLL Serum"


def serum_path(key, project=None):
    if key.startswith(PROJECT):
        import re

        leaf = key[len(PROJECT) :]
        require(
            project is not None
            and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9 -]{0,31} [0-9a-f]{16}\.SerumPreset", leaf
            ),
            "Invalid project preset",
        )
        path = project / PATCHES / leaf
        require(
            path.resolve() == path and path.is_file() and path.stat().st_nlink == 1,
            "Missing or linked patch",
        )
        return path
    require(
        key and not Path(key).anchor and ":" not in key and ".." not in Path(key).parts,
        "Expected a relative library key",
    )
    path = ROOT / key
    require(
        path.resolve() == path
        and path.is_relative_to(ROOT)
        and path.relative_to(ROOT).as_posix() == key
        and path.suffix.lower() == ".serumpreset"
        and path.is_file(),
        "Choose an existing Serum 2 library entry",
    )
    return path


def serum_info(key, project=None):
    path = serum_path(key, project)
    with path.open("rb") as f:
        require(f.read(9) == b"XferJson\x00", "Unrecognized Serum file")
        f.seek(0)
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if key.startswith(PROJECT):
        require(
            path.stem.endswith(" " + digest[:16]),
            "Edited project preset. Use a fresh version.",
        )
    return dict(name=path.stem, key=key, source="serum", sha256=digest)


async def exact(b, name, key):
    require(
        name.lower().endswith((".adv", ".adg")) and 1 < len(name) <= 128,
        "Select a Live sound",
    )
    rows = (
        await b.tool(
            "browser_search", category="sounds", query=name[:-4], max_results=100
        )
    )["results"]
    hits = {
        r["id"]: r
        for r in rows
        if r.get("uri") == key and r.get("name") == name and r.get("kind") == "preset"
    }
    require(len(hits) == 1, "Missing or ambiguous Live sound")
    row = next(iter(hits.values()))
    return dict(
        source="live", name=name, key=key, path=row["path"], library=row["source"]
    ), row["id"]


async def load_live(b, tx):
    spec = tx["spec"]
    entry = spec["preset"]
    if "rack" in entry:
        found = entry
        require(
            serum_info(entry["key"], b.expected.parent)["sha256"] == entry["sha256"],
            "Serum preset changed",
        )
        item = await serum_rack.resolve(b, entry)
    else:
        found, item = await exact(b, entry["name"], entry["key"])
    tid = tx["owned"]
    path = f"id {tid} devices"
    check_copy(b.song(), b.expected)
    require(
        found == entry
        and type(item) is int
        and b.song()["$id"] == tx["song"]
        and b.get(f"live_set tracks {spec['track']}", "name")["$id"] == tid
        and b.get(path, "name class_name") == [],
        "Sound or destination changed",
    )
    with anyio.CancelScope(shield=True):
        result = await b.tool("browser_load", track=spec["track"], item=item)
    devices = b.get(path, "name class_name")
    require(len(devices) == 1, "Expected one top-level instrument or Rack")
    tx["instrument"] = devices[0]["$id"]
    spec["instrument"] = devices[0]["name"]
    require(
        result.get("loaded") == entry.get("rack", entry["name"]),
        "Unexpected browser response",
    )
    if "rack" in entry:
        tx["synth"] = serum_rack.verify(b, devices[0], entry)
    return {"$id": tid}


def verify_selection(entry, displayed):
    require(
        entry == serum_info(entry["key"]) and displayed == entry["name"],
        "Check the displayed Serum preset and library file",
    )
