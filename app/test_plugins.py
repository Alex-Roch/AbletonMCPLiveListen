"""Synthetic browser results and Configure transaction boundaries."""

import asyncio
import copy
from types import SimpleNamespace
import pytest
import companion as api
import edits
import plugins
from listening import save

ITEM = dict(
    name="Test One", kind="item", uri="query:Plugins#VST3:Maker:Test%20One", id=77
)
ENTRY = ("Test One", "Maker", True)


@pytest.mark.parametrize(
    "role,kind", [("instr", "instrument"), ("audiofx", "effect"), ("other", None)]
)
def test_role_from_index(role, kind):
    result = plugins.identify(ITEM, {f"device:vst3:{role}:abc": ENTRY})
    assert (result and result["kind"]) == kind


def test_refuse_uncertain_loads():
    key = "device:vst3:audiofx:test"
    for index in (
        {},
        {key: ENTRY, "device:vst3:instr:new": ENTRY},
        {key: ("Test One", "Maker", False)},
        {key: ("Test One", "Someone", True)},
    ):
        assert plugins.identify(ITEM, index) is None
    for changed in (
        dict(uri="file://local"),
        dict(kind="folder"),
        dict(name="Test One FX"),
    ):
        assert plugins.identify(dict(ITEM, **changed), {key: ENTRY}) is None


def test_exact(monkeypatch):
    async def search(b, query):
        return [(ITEM, 77)] * b

    monkeypatch.setattr(plugins, "search", search)
    for count, name, uri in [
        (0, "Test One", ITEM["uri"]),
        (2, "Test One", ITEM["uri"]),
        (1, "Test", ITEM["uri"]),
        (1, "Test One", "guess"),
    ]:
        with pytest.raises(RuntimeError):
            asyncio.run(plugins.exact(count, name, uri))
    assert asyncio.run(plugins.exact(1, "Test One", ITEM["uri"]))[1] == 77


def test_instrument_cannot_replace_track(monkeypatch):
    async def exact(*args):
        return dict(kind="instrument"), 77

    monkeypatch.setattr(plugins, "exact", exact)
    monkeypatch.setattr(api, "live", lambda: None)
    monkeypatch.setattr(api, "bind", lambda *a: None)
    monkeypatch.setattr(api, "pending", lambda b: [])
    with pytest.raises(RuntimeError, match="new track"):
        asyncio.run(
            api.try_plugin("session", "Test One", "uri", 1, 1, "intent", track=2)
        )


@pytest.mark.parametrize("kind", ["effect", "instrument"])
def test_load_routes(kind, monkeypatch):
    info = dict(kind=kind, name="Test One", uri=ITEM["uri"])

    async def exact(*args):
        return info, 77

    monkeypatch.setattr(plugins, "exact", exact)
    existing = {"$id": 5, "class_name": "Operator", "name": "Original"}
    chain = [] if kind == "instrument" else [existing]
    tx = dict(
        song=123,
        before=dict(track={"$id": 9}, devices=chain.copy()),
        spec=dict(kind=kind, track=3, plugin=info, **{kind: "Test One"}),
    )
    if kind == "instrument":
        tx["owned"] = 9

    async def tool(method, track, item):
        assert method == "browser_load" and track == 3 and item == 77
        chain.append({"$id": 6, "name": "Test One", "class_name": "PluginDevice"})
        return dict(loaded="Test One")

    b = SimpleNamespace(
        tool=tool,
        song=lambda: {"$id": 123},
        get=lambda path, props: chain if path.endswith("devices") else {"$id": 9},
    )
    if kind == "instrument":
        chain.append(existing)
        with pytest.raises(RuntimeError, match="Destination"):
            asyncio.run(plugins.load(b, tx))
        chain.clear()
    assert asyncio.run(plugins.load(b, tx)) == {"$id": 9}
    assert tx["instrument" if kind == "instrument" else "owned"] == 6
    assert chain[:-1] == tx["before"]["devices"]


def controls():
    return dict(
        track={"$id": 1},
        device={"$id": 2},
        parameters=[
            {
                "$id": 3,
                "name": "Device On",
                "value": 1,
                "min": 0,
                "max": 1,
                "automation_state": 0,
            }
        ],
    )


def test_configure_identity():
    before = controls()
    after = copy.deepcopy(before)
    after["parameters"].insert(0, {"$id": 4, "name": "Env"})
    assert plugins.additions(before, after) == [after["parameters"][0]]
    after["parameters"][1]["value"] = 0
    with pytest.raises(RuntimeError):
        plugins.additions(before, after)
    with pytest.raises(RuntimeError):
        plugins.additions(before, dict(before, device={"$id": 9}))


def test_pending_configure(tmp_path, monkeypatch):
    token = "c" * 32
    b = SimpleNamespace(
        expected=tmp_path,
        folder=tmp_path,
        song=lambda: {"$id": 10},
        fingerprint=lambda **kw: "scope",
    )
    tx = dict(
        original=controls(),
        spec=dict(track=0),
        device=1,
        view={},
        scope="scope",
        song=10,
        set=str(tmp_path),
        after={},
        a={},
        bar=1,
        bars=2,
        intent="test",
    )
    save(tmp_path / (token + "-configure.json"), tx)
    assert api.pending(b) == [token]
    monkeypatch.setattr(edits, "check_copy", lambda *a: None)
    monkeypatch.setattr(edits, "readback", lambda *a: {})
    now = controls()
    monkeypatch.setattr(edits, "parameters", lambda *a: now)
    with pytest.raises(RuntimeError, match="newly exposed"):
        asyncio.run(edits.complete(b, token, "Drive"))
    now["parameters"].append(
        {"$id": 5, "name": "Drive", "is_enabled": True, "automation_state": 0}
    )

    async def finish(b, tx, *a):
        return tx["spec"]["exposed"]

    monkeypatch.setattr(edits, "finish_pair", finish)
    assert asyncio.run(edits.complete(b, token, "Drive")) == now["parameters"][1:]
    b.fingerprint = lambda **kw: "unrelated change"
    with pytest.raises(RuntimeError, match="chain"):
        asyncio.run(edits.complete(b, token, "Drive"))
    save(tmp_path / (token + "-decision.json"), {})
    assert not api.pending(b)


def test_retry_after_owned_track_removed(monkeypatch):
    monkeypatch.setattr(edits, "check_copy", lambda *a: None)
    tx = dict(
        spec=dict(kind="instrument"),
        before=dict(tracks=[7]),
        initial="orig",
        set="x",
        song=3,
        view={"detail_clip": "Rim"},
    )
    state = dict(view={"detail_clip": None})
    b = SimpleNamespace(
        expected="x",
        song=lambda: {"$id": 3},
        get=lambda *a: [{"$id": 7}],
        state=lambda: copy.deepcopy(state),
        verify_restore=lambda s, strict: state.update(s),
        fingerprint=lambda **kw: "orig"
        if kw.get("expected_view", state["view"]) == tx["view"]
        else "other",
    )
    assert edits.resolve(b, tx, "revert")["verified"] and state["view"] == tx["view"]
    b.fingerprint = lambda **kw: "human edit"
    with pytest.raises(RuntimeError):
        edits.resolve(b, tx, "revert")
