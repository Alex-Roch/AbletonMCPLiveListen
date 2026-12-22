"""The song map on synthetic saved files, and new parts that join a group or duck."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import companion as api
import edits
import live_files
import songmap
from test_agent_workflow import enabled, write  # noqa: F401
from test_composition import PART, session  # noqa: F401
from test_handover import bars, clip, device, saved, track


def midi(bar, count, rows, loop=None, first=0):
    """A MIDI clip. rows maps a pitch to its note starts, loop is its length in beats."""
    keys = "".join(
        f'<KeyTrack><MidiKey Value="{key}"/><Notes>'
        + "".join(
            f'<MidiNoteEvent Time="{t}" Duration="0.2" Velocity="90"/>' for t in at
        )
        + "</Notes></KeyTrack>"
        for key, at in rows.items()
    )
    start, length = (bar - 1) * 4, count * 4
    return (
        f'<MidiClip Id="0"><CurrentStart Value="{start}"/><CurrentEnd Value="{start + length}"/>'
        f'<Loop><LoopStart Value="0"/><LoopEnd Value="{loop or length}"/>'
        f'<StartRelative Value="{first}"/><LoopOn Value="{str(bool(loop)).lower()}"/></Loop>{keys}</MidiClip>'
    )


def rack(**names):
    branches = "".join(
        f'<DrumBranch><Name><EffectiveName Value="{name}"/></Name><BranchInfo>'
        f'<ReceivingNote Value="{128 - int(key[1:])}"/></BranchInfo></DrumBranch>'
        for key, name in names.items()
    )
    return f'<DrumGroupDevice Id="1"><On><Manual Value="true"/></On><Branches>{branches}</Branches></DrumGroupDevice>'


def test_map_shows_sections_drums_and_sidechain(tmp_path):
    ducker = device("PluginDevice", 0, True, "Ducker", key=5)
    drop = {36: [0, 2.5], 38: [1, 3], 42: [0.5]}
    half = {36: [0], 38: [2]}
    path = saved(
        tmp_path / "a.als",
        track(1, "music", kind="Group", devices=ducker),
        track(2, "Vocal", bars(1, 9, what="v"), group=1),
        track(3, "strings", bars(1, 9, what="s"), group=1),
        track(4, "pno", bars(1, 9, what="p"), group=1),
        track(5, "Kick", "".join(clip(b) for b in range(9, 17)), muted=True),
        track(
            6,
            "Harbor",
            midi(9, 4, drop, loop=4) + midi(13, 4, half, loop=4),
            kind="Midi",
            devices=rack(k36="Boom", k38="Shell", k42="hat"),
        ),
        track(7, "Mist", midi(9, 8, {30: [0]}, loop=16), kind="Midi"),
        track(8, "bass", bars(9, what="b")),
        track(9, "riser", bars(9, what="r")),
    )
    r = songmap.build(path, 140)
    assert [s["bars"] for s in r["sections"]] == ["1-8", "9-12", "13-16"]
    first, second, third = r["sections"]
    assert first["in"] == [1, 2, 3] and "drums" not in first
    assert second["in"] == [5, 6, 7, 8] and "out" not in second
    assert second["drums"] == "kick 1 3.5; snare 2 4 (full time)"
    assert third["drums"] == "kick 1; snare 3 (half time)"
    rows = {row[1]: dict(zip(r["columns"], row)) for row in r["tracks"]}
    assert rows["music"]["role"] == "group" and rows["Vocal"]["group"] == 0
    assert "ducked" in rows["Vocal"]["state"] and rows["Kick"]["state"] == "muted"
    assert rows["Harbor"]["role"] == "drums" and rows["Mist"]["role"] == "low notes"
    assert rows["Mist"]["bars"] == "9, 13"
    assert r["sidechain"] == [
        "Kick (4) ducks music (0) with Ducker, Post FX. Trigger muted, still ducks"
    ]


@pytest.mark.parametrize(
    "rows,text",
    [
        ({36: [0], 38: [2]}, "kick 1; snare 3 (half time)"),
        ({36: [0, 2.5], 40: [1, 3]}, "kick 1 3.5; snare 2 4 (full time)"),
        (
            {36: [0, 1, 2, 3], 39: [1, 3]},
            "kick 1 2 3 4; snare 2 4 (four on the floor, full time)",
        ),
        ({42: [0, 1]}, None),
    ],
)
def test_drum_feel_is_described_not_judged(tmp_path, rows, text):
    path = saved(
        tmp_path / "a.als",
        track(
            1,
            "x",
            midi(1, 4, rows, loop=4),
            kind="Midi",
            devices=rack(k36="", k38="", k39="", k40="", k42=""),
        ),
    )
    assert songmap.build(path, 120)["sections"][0].get("drums") == text


def test_loops_unroll_from_their_offset(tmp_path):
    path = saved(
        tmp_path / "a.als",
        track(1, "x", midi(2, 2, {60: [0, 3]}, loop=4, first=3), kind="Midi"),
    )
    node = songmap.handover.load(path)["tracks"]["1"]
    (only,) = songmap.events(node)
    assert [n[0] for n in songmap.notes(only)] == [4, 5, 8, 9]


def test_repeats_name_what_is_missing(tmp_path):
    intro = [track(9, "pad", bars(1, what="x"))]
    layers = [
        track(i, name, bars(9, 25, what=name))
        for i, name in enumerate(("vocal", "bass", "lead", "keys"), 1)
    ]
    path = saved(
        tmp_path / "a.als", *intro, *layers, track(10, "shaker", bars(9, what="h"))
    )
    r = songmap.build(path, 120)
    last = r["sections"][-1]
    assert last["bars"] == "25-32" and last["repeats"] == "9-16"
    assert last["without"] == [5]


def test_locators_and_automation_are_used(tmp_path):
    path = saved(tmp_path / "a.als", track(1, "a", bars(1, 9)))
    import gzip

    text = gzip.open(path).read().decode()
    marks = "".join(
        f'<Locator Id="{i}"><Time Value="{t}"/><Name Value="{n}"/></Locator>'
        for i, (t, n) in enumerate(((0, "Intro"), (32, "Drop")))
    )
    text = text.replace(
        "</LiveSet>", f"<Locators><Locators>{marks}</Locators></Locators></LiveSet>"
    )
    text = text.replace(
        "<Mixer><Speaker>",
        '<Mixer><Volume><Manual Value="0.5"/><AutomationTarget Id="77"/></Volume><Speaker>',
        1,
    ).replace(
        "<DeviceChain><Mixer><Volume>",
        "<AutomationEnvelopes><Envelopes><AutomationEnvelope><EnvelopeTarget>"
        '<PointeeId Value="77"/></EnvelopeTarget></AutomationEnvelope></Envelopes>'
        "</AutomationEnvelopes><DeviceChain><Mixer><Volume>",
        1,
    )
    with gzip.open(path, "wb") as f:
        f.write(text.encode())
    r = songmap.build(path, 120)
    assert [(s["name"], s["bars"]) for s in r["sections"]] == [
        ("Intro", "1-8"),
        ("Drop", "9-16"),
    ]
    row = dict(zip(r["columns"], r["tracks"][0]))
    assert row["fader_db"] == -6.0 and row["state"] == "volume automated"


def test_plain_clip_names_give_way_to_the_file(tmp_path):
    text = clip(1, what="C:/x/dusty break").replace(
        "<SampleRef>", '<Name Value="Audio 2"/><SampleRef>'
    )
    path = saved(tmp_path / "a.als", track(1, "5-Audio", text))
    row = songmap.build(path, 120)["tracks"][0]
    assert row[6] == "dusty break" and row[2] == "drums"


def test_ranges_and_roles():
    assert songmap.ranges({0, 1, 2, 7}) == "1-3, 8"
    many = songmap.ranges(range(0, 40, 2))
    assert many.endswith("~") and many.count(",") == songmap.RANGES - 1
    for name, wanted in {
        "loop_85_vocal_hook": "vocal",
        "Sub": "sub",
        "Substance": "",
        "That one": "",
        "Bass drum": "kick",
        "open hat 3": "hats",
        "Drums / two-step": "drums",
    }.items():
        assert songmap.role(name) == wanted, name


def test_song_map_tool_reads_only(session, tmp_path, monkeypatch):  # noqa: F811
    b, sim, call = session
    saved(b.expected, track(1, "bass", bars(1)))
    monkeypatch.setattr(live_files, "window", lambda path: (1, None, True))
    import asyncio

    stamp = b.fingerprint()
    r = asyncio.run(api.song_map())
    assert r["bars"] == 8 and "unsaved" in r and b.fingerprint() == stamp


@pytest.fixture
def grouped(session):  # noqa: F811
    """Track 0 is a group around 1 and 2. New tracks join by position, as in Live."""
    b, sim, call = session
    song = sim.song
    while len(song.tracks) < 4:
        song.create_midi_track(-1)
    for t in song.tracks:
        for name in ("is_frozen", "is_grouped", "arm", "implicit_arm", "solo"):
            object.__setattr__(t, name, False)
        object.__setattr__(t, "group_track", None)
        object.__setattr__(t, "is_foldable", False)
    group = song.tracks[0]
    group.is_foldable = True
    for t in song.tracks[1:3]:
        t.is_grouped, t.group_track = True, group
    kind = type(song)
    real = kind.create_midi_track

    def create(self, index):
        inside = (
            index != -1 and index < len(self.tracks) and self.tracks[index].is_grouped
        )
        t = real(self, index)
        for name in ("is_frozen", "arm", "implicit_arm", "solo", "is_foldable"):
            object.__setattr__(t, name, False)
        object.__setattr__(t, "is_grouped", inside)
        object.__setattr__(t, "group_track", group if inside else None)
        return t

    kind.create_midi_track = create
    yield b, sim, call
    kind.create_midi_track = real


def test_parts_join_a_group_and_roll_back(grouped):
    b, sim, call = grouped
    stamp = b.fingerprint()
    ids = [t._live_ptr for t in sim.song.tracks]
    name = sim.song.tracks[0].name
    ops = [
        dict(op="set", track=3, field="volume", value=0.5),
        dict(PART, group=name),
        dict(op="set", track=3, field="pan", value=0.25),
        dict(PART, alias="two", name="Two", group=0),
        dict(op="set", track="two", field="volume", value=0.4),
        dict(op="set", track="lead", field="volume", value=0.3),
    ]
    r = write(call, ops)
    now = sim.song.tracks
    lead, two = (now[r["aliases"][a]] for a in ("lead", "two"))
    assert [t._live_ptr for t in now if t not in (lead, two)] == ids
    assert lead.group_track is now[0] and two.group_track is now[0]
    assert r["aliases"] == {"lead": 2, "two": 3}
    assert (
        lead.mixer_device.volume.value == 0.3 and two.mixer_device.volume.value == 0.4
    )
    last = next(t for t in now if t._live_ptr == ids[3])
    assert last.mixer_device.volume.value == 0.5
    assert last.mixer_device.panning.value == 0.25
    assert call("rollback", ticket=r["ticket"])["verified"] and b.fingerprint() == stamp


def test_group_needs_a_group_and_a_new_part(grouped):
    _, _, call = grouped
    with pytest.raises(ToolError, match="Choose a group"):
        call(operations=[dict(PART, group=3)])
    old = {k: v for k, v in PART.items() if k not in ("alias", "instrument")}
    with pytest.raises(ToolError, match="cannot move"):
        call(operations=[dict(old, track=3, group=0)])


def test_compressor_ducks_from_a_pad(session, monkeypatch):  # noqa: F811
    b, sim, call = session
    chosen = {}
    offered = dict(
        type=["1-MIDI", "Drums", "No Input"],
        channel=[
            "Pre FX",
            "Post FX",
            "Drum Rack | Kick | Pre FX",
            "Drum Rack | Kick | Post FX",
        ],
    )

    def pick(bridge, ident, what, wanted, fits):
        hits = [n for n in offered[what] if fits(n)]
        edits.require(len(hits) == 1, f"offers {offered[what]}")
        chosen[what] = hits[0]

    monkeypatch.setattr(edits, "pick", pick)
    monkeypatch.setattr(edits, "keyed", lambda b, i: " | ".join(chosen.values()))
    monkeypatch.setattr(
        edits, "named", lambda rows, name, label="control": 1 if name == "Drums" else 0
    )
    sim.song.tracks[1].name = "Drums"
    stamp = b.fingerprint()
    duck = dict(
        op="effect", track=0, effect="Compressor", sidechain="Drums", tap="kick"
    )
    r = write(call, [duck])
    assert r["changes"][0]["sidechain"] == "Drums | Drum Rack | Kick | Post FX"
    assert call("rollback", ticket=r["ticket"])["verified"] and b.fingerprint() == stamp
    for wrong, text in (
        (dict(duck, effect="Reverb"), "Only Compressor"),
        (dict(duck, sidechain=0), "duck itself"),
    ):
        with pytest.raises(ToolError, match=text):
            call(operations=[wrong], request_id=text)
    bad = call(operations=[dict(duck, tap="Snare")], request_id="bad", apply=True)
    assert not bad["verified"] and "Verified restored" in bad["recovery"]
    assert b.fingerprint() == stamp
