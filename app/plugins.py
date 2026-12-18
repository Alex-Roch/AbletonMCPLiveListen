"""Join Live browser items to the local scan index. Never load a fuzzy result."""

from urllib.parse import unquote
import favorites
from listening import require


def identify(item, index):
    head, sep, tail = item.get("uri", "").partition("#")
    parts = tail.split(":")
    if (
        head != "query:Plugins"
        or not sep
        or len(parts) != 3
        or parts[0] not in ("VST3", "VST", "VST2")
    ):
        return None
    fmt, vendor, name = map(unquote, parts)
    if not vendor or name != item["name"] or item.get("kind") != "item":
        return None
    prefix = "device:vst3:" if fmt == "VST3" else "device:vst:"
    matches = [
        key
        for key, (n, v, enabled) in index.items()
        if key.startswith(prefix) and n == name and v == vendor and enabled
    ]
    if len(matches) != 1:
        return None
    role = {"instr": "instrument", "audiofx": "effect"}.get(matches[0].split(":")[2])
    if role:
        return dict(name=name, vendor=vendor, format=fmt, kind=role, uri=item["uri"])
    return None


async def search(b, query):
    require(1 <= len(query.strip()) <= 100, "Search for an installed plug-in by name")
    result = await b.tool(
        "browser_search", query=query, category="plugins", max_results=100
    )
    index = favorites.index(favorites.database())
    return [
        (info, row["id"]) for row in result["results"] if (info := identify(row, index))
    ]


async def exact(b, name, uri):
    matches = [
        (info, ident)
        for info, ident in await search(b, name)
        if info["uri"] == uri and info["name"] == name
    ]
    require(
        len(matches) == 1 and type(matches[0][1]) is int,
        "Choose one exact name and URI from plugin_search. No substitutions.",
    )
    return matches[0]


async def load(b, tx):
    spec = tx["spec"]
    info, item_id = await exact(b, spec[spec["kind"]], spec["plugin"]["uri"])
    require(
        info == spec["plugin"] and info["kind"] == spec["kind"],
        "Plug-in classification changed",
    )
    instrument = info["kind"] == "instrument"
    before = [] if instrument else tx["before"]["devices"]
    tid = tx["owned"] if instrument else tx["before"]["track"]["$id"]
    path = "id " + str(tid) + " devices"
    require(
        b.get("live_set tracks " + str(spec["track"]), "name")["$id"] == tid
        and b.get(path, "name class_name") == before
        and b.song()["$id"] == tx["song"],
        "Destination changed before loading",
    )
    # A cancellation can land after Live loads the device but before its
    # browser response arrives. Finish identity verification first.
    import anyio

    with anyio.CancelScope(shield=True):
        result = await b.tool("browser_load", track=spec["track"], item=item_id)
    chain = b.get(path, "name class_name")
    require(
        len(chain) == len(before) + 1
        and chain[:-1] == before
        and chain[-1]["class_name"] == "PluginDevice"
        and chain[-1]["name"] == info["name"]
        and chain[-1]["$id"] not in [x["$id"] for x in before],
        "Unexpected plug-in chain. Inspect the copy before continuing.",
    )
    tx["instrument" if instrument else "owned"] = chain[-1]["$id"]
    require(result.get("loaded") == info["name"], "Unexpected browser result")
    return {"$id": tid}


def additions(before, after):
    require(
        before["device"] == after["device"] and before["track"] == after["track"],
        "Configure target changed",
    )
    by_id = {p["$id"]: p for p in after["parameters"]}
    require(len(by_id) == len(after["parameters"]), "Duplicate Live parameter identity")
    for old in before["parameters"]:
        current = by_id.pop(old["$id"], None)
        require(
            current
            and all(
                current[k] == old[k]
                for k in ("name", "value", "automation_state", "min", "max")
            ),
            "Previously exposed parameter changed. Check the plug-in.",
        )
    return list(by_id.values())
