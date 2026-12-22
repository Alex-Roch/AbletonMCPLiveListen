"""The closing check on synthetic saved files, and retiring tracks in the simulated Set."""

import asyncio
import gzip

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from MCP_Server import fake_live

import companion as api
import edits
import efficient
import handover
import listening
import live_files
import track_ops
from test_agent_workflow import enabled, write  # noqa: F401
from test_composition import PART, session  # noqa: F401

BAR = 4


def device(
    tag="Eq8",
    ident=0,
    on=True,
    name="",
    key=None,
    sidechain=True,
    inner="",
    tap="PostFxOut",
):
    side = (
        f'<SideChain><OnOff><Manual Value="{str(sidechain).lower()}"/></OnOff><RoutedInput>'
        f'<Routable><Target Value="AudioIn/Track.{key}/{tap}"/></Routable></RoutedInput></SideChain>'
        if key
        else ""
    )
    desc = (
        f'<PluginDesc><Vst3PluginInfo Id="0"><Name Value="{name}"/></Vst3PluginInfo></PluginDesc>'
        if name
        else ""
    )
    if inner:
        inner = (
            f'<Branches><AudioEffectBranch Id="0"><DeviceChain><AudioToAudioDeviceChain>'
            f"<Devices>{inner}</Devices></AudioToAudioDeviceChain></DeviceChain></AudioEffectBranch></Branches>"
        )
    return (
        f'<{tag} Id="{ident}"><On><Manual Value="{str(on).lower()}"/></On>'
        f"{desc}{side}{inner}</{tag}>"
    )


def clip(bar, bars=1, what="a", disabled=False):
    return (
        f'<AudioClip Id="0" Time="{(bar - 1) * BAR}"><CurrentStart Value="{(bar - 1) * BAR}"/>'
        f'<CurrentEnd Value="{(bar - 1 + bars) * BAR}"/><Disabled Value="{str(disabled).lower()}"/>'
        f'<SampleRef><FileRef><Path Value="{what}.wav"/></FileRef></SampleRef></AudioClip>'
    )


def track(ident, name, clips="", kind="Audio", group=-1, muted=False, devices=""):
    return (
        f'<{kind}Track Id="{ident}"><Name><EffectiveName Value="{name}"/></Name>'
        f'<TrackGroupId Value="{group}"/><DeviceChain><Mixer><Speaker>'
        f'<Manual Value="{str(not muted).lower()}"/></Speaker></Mixer><MainSequencer><Sample>'
        f"<ArrangerAutomation><Events>{clips}</Events></ArrangerAutomation></Sample></MainSequencer>"
        f"<DeviceChain><Devices>{devices}</Devices></DeviceChain></DeviceChain></{kind}Track>"
    )


def saved(path, *tracks, meter=201):
    text = (
        '<?xml version="1.0" encoding="UTF-8"?><Ableton Creator="Ableton Live 12.4.5"><LiveSet>'
        f"<Tracks>{''.join(tracks)}</Tracks><MainTrack><DeviceChain><Mixer><TimeSignature>"
        f'<Manual Value="{meter}"/></TimeSignature></Mixer></DeviceChain></MainTrack>'
        "</LiveSet></Ableton>"
    )
    with gzip.open(path, "wb") as f:
        f.write(text.encode())
    return path


def bars(*starts, what="a"):
    """Eight-bar clips. Bars 17-32 play what bars 1-16 did."""
    return "".join(clip(b, 8, f"{what}{(b - 1) % 16}") for b in starts)


def song(path, remix=False):
    """A ducked group, its trigger and a drum group. The remix makes common slips."""
    later = (1, 9, 17, 25) if remix else (1, 9)
    first = (1, 9)
    ducker = device("PluginDevice", 0, not remix, "Ducker", key=35)
    rows = [
        track(10, "music", kind="Group", devices=ducker + device("Eq8", 1)),
        track(11, "vocal", bars(*later, what="v"), group=10),
        track(12, "strings", bars(*later, what="s"), group=10),
        track(13, "piano", bars(*later, what="p"), group=10),
        track(14, "shaker", bars(*first, what="h")),
        track(
            15,
            "bass",
            bars(*first, what="b"),
            muted=remix,
            devices=device("Eq8", 0, True),
        ),
        track(20, "drums", kind="Group", muted=remix),
        track(35, "kick", bars(*first, what="k"), group=20),
        track(
            16,
            "pad",
            bars(*later, what="d"),
            devices=device(
                "AudioEffectGroupDevice", 3, inner=device("Reverb", 7, not remix)
            ),
        ),
        track(17, "spare", bars(1), muted=True),
    ]
    if remix:
        rows += [
            track(40, "Mist | Gm9", bars(17, 25, what="n"), devices=device("Operator")),
            track(41, "Drums / two-step", bars(17, 25, what="r")),
        ]
    return saved(path, *rows)


def test_finds_what_the_first_remix_left_open(tmp_path):
    source = handover.load(song(tmp_path / "a.als"))
    copy = handover.load(song(tmp_path / "b.als", remix=True))
    found = handover.compare(source, copy)
    assert found["ducking"] == [
        "Ducker on 'music' is off, so nothing ducks there",
        "'kick' triggers Ducker on 'music' and is silent but still ducks it. "
        "Check that this follows the new kick",
        "'kick' triggers Ducker on 'music' and has no clips after bar 16",
        "New tracks outside 'music' are not ducked: Mist | Gm9, Drums / two-step",
    ]
    assert found["switched_off"] == ["Reverb on 'pad' is off"]
    assert found["muted_leftovers"] == ["bass", "drums (group of 1)"]
    assert found["missing_in_repeats"] == [
        "Bars 17-32 repeat bars 1-16 without: shaker"
    ]
    assert found["unclear_names"] == ["Mist | Gm9 (Operator)"]
    assert "retired" not in found


def test_untouched_or_deliberate_sets_are_quiet(tmp_path):
    source = handover.load(song(tmp_path / "a.als"))
    assert handover.compare(source, source) == {}
    # A repeat that was already thinner in the original is not news.
    thin = [
        track(1, "vocal", bars(1, 17, what="v")),
        track(2, "strings", bars(1, 17, what="s")),
        track(3, "piano", bars(1, 17, what="p")),
        track(4, "shaker", bars(1, what="h")),
    ]
    old = handover.load(saved(tmp_path / "c.als", *thin))
    assert handover.dropped(old) and handover.compare(old, old) == {}


def test_reads_meter_compressor_keys_and_disabled_clips(tmp_path):
    rows = [
        track(1, "kick", clip(1) + clip(2, disabled=True)),
        track(2, "a", clip(1), devices=device("Compressor2", key=1)),
        track(3, "b", clip(1), devices=device("Compressor2", key=1, sidechain=False)),
        track(4, "c", clip(1), devices=device("Compressor2", key=99)),
    ]
    path = saved(tmp_path / "a.als", *rows, meter=2 + 99 * 2)
    found = handover.load(path)
    assert found["measure"] == 3 and len(found["tracks"]["1"]["clips"]) == 1
    assert [i for i, _, _ in handover.duckers(found)] == ["2"]
    assert handover.triggers(path) == {"kick": ["a"]}
    assert found["tracks"]["2"]["routes"] == {"1"}


class Activator(fake_live.FakeParam):
    """Live links a track's activator and its mute flag. The upstream fake has neither."""

    def __init__(self, owner):
        super().__init__("Track Activator", 1.0)
        object.__setattr__(self, "owner", owner)

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        if name == "value" and "owner" in self.__dict__:
            self.owner.mute = not value


def activators(sim):
    for t in sim.song.tracks:
        for name in ("is_frozen", "is_grouped", "arm", "implicit_arm", "solo"):
            object.__setattr__(t, name, False)
        if "track_activator" not in t.mixer_device.__dict__:
            object.__setattr__(t.mixer_device, "track_activator", Activator(t))


@pytest.mark.parametrize(
    "tap,own,note",
    [
        ("TrackOut", True, "is muted, which stops the ducking"),
        ("TrackOut", False, "still ducks it"),
        ("PostFxOut", True, "still ducks it"),
        ("PreFxOut", True, "still ducks it"),
    ],
)
def test_a_muted_trigger_stops_only_after_its_mixer(tmp_path, tap, own, note):
    def build(name, muted):
        rows = [
            track(1, "drums", kind="Group", muted=muted and not own),
            track(2, "kick", clip(1), group=1, muted=muted and own),
            track(3, "pad", clip(1), devices=device("Compressor2", key=2, tap=tap)),
        ]
        return handover.load(saved(tmp_path / name, *rows))

    found = handover.compare(build("a.als", False), build("b.als", True))
    assert len(found["ducking"]) == 1 and note in found["ducking"][0]
    assert found.get("muted_leftovers", []) == ([] if own else ["drums (group of 1)"])


def test_retire_rolls_back_and_spares_the_trigger(session, monkeypatch):  # noqa: F811
    b, sim, call = session
    activators(sim)
    names = [t.name for t in sim.song.tracks]
    monkeypatch.setattr(
        handover, "triggers", lambda path: {names[1].casefold(): ["music"]}
    )
    stamp = b.fingerprint()
    with pytest.raises(ToolError, match="triggers the ducking on music"):
        call(operations=[dict(op="retire", track=names[1])])
    r = write(call, [dict(op="retire", track=names[0])])
    old = sim.song.tracks[0]
    assert old.name == "(old) " + names[0] and old.color_index == handover.GREY
    assert old.mixer_device.track_activator.value == 0
    with pytest.raises(ToolError, match="already retired"):
        call(operations=[dict(op="retire", track=0)], request_id="again")
    assert call("rollback", ticket=r["ticket"])["verified"] and b.fingerprint() == stamp
    assert sim.song.tracks[0].name == names[0]


@pytest.fixture
def closing(session, tmp_path, monkeypatch):  # noqa: F811
    """A simulated copy whose saved file always mirrors the open tracks."""
    b, sim, call = session
    activators(sim)
    monkeypatch.setattr(handover, "triggers", lambda path: {})
    copy = b.expected
    extra = {}
    source = saved(tmp_path / "source.als", track(100, "x"))
    saves = []

    async def checkpoint(bridge, expected):
        rows = []
        for t in sim.song.tracks:
            rows.append(track(t._live_ptr, t.name, devices=extra.get(t.name, "")))
        saved(copy, *rows)
        saves.append(len(rows))
        return api.checksum(copy)

    monkeypatch.setattr(live_files, "checkpoint", checkpoint)
    monkeypatch.setattr(
        api, "reservation", lambda token: (None, dict(source=str(source)), copy)
    )
    return b, sim, call, extra, saves


def test_remove_retired_keeps_a_complete_version(closing):
    b, sim, call, _, saves = closing
    names = [t.name for t in sim.song.tracks]
    with pytest.raises(ToolError, match="Nothing is retired"):
        call("remove_retired")
    first = write(call, [PART], "part")
    write(call, [dict(op="retire", track=0), dict(op="retire", track=2)], "old")
    r = call("remove_retired")
    assert r["removed"] == ["(old) " + names[0], "(old) " + names[2]]
    assert [t.name for t in sim.song.tracks][:1] == [names[1]]
    full = handover.load(r["complete_version"])
    assert len(full["tracks"]) == len(names) + 1
    assert len(handover.load(r["path"])["tracks"]) == len(names) - 1 and len(saves) == 2
    with pytest.raises(ToolError, match="[Cc]hanged"):
        call("rollback", ticket=first["ticket"])


def test_remove_retired_spares_tracks_still_in_use(closing):
    b, sim, call, extra, _ = closing
    write(call, [dict(op="retire", track=0)], "old")
    count = len(sim.song.tracks)
    source = sim.song.tracks[0]._live_ptr
    extra[sim.song.tracks[1].name] = device("Compressor2", key=source)
    with pytest.raises(ToolError, match="still take a signal from: .old."):
        call("remove_retired")
    assert len(sim.song.tracks) == count
    assert not list(b.expected.parent.glob("*complete*"))


def test_remove_retired_stops_on_another_change(closing, monkeypatch):
    b, sim, call, _, _ = closing
    write(call, [dict(op="retire", track=0)], "old")
    real = edits.call

    def meddled(bridge, path, method, *args):
        out = real(bridge, path, method, *args)
        sim.song.tracks[1].mixer_device.volume.value = 0.2
        return out

    monkeypatch.setattr(edits, "call", meddled)
    with pytest.raises(ToolError, match="complete version is .*complete.als"):
        call("remove_retired")


def test_finish_check_adds_live_state_and_style(closing, tmp_path, monkeypatch):
    b, sim, call, _, _ = closing
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "style.md").write_text("## Names\n- Sub\n")
    monkeypatch.setattr(api, "RUNS", runs)
    monkeypatch.setattr(live_files, "window", lambda path: (1, None, True))
    source = song(tmp_path / "source.als")
    song(b.expected, remix=True)
    monkeypatch.setattr(
        api, "reservation", lambda token: (None, dict(source=str(source)), b.expected)
    )
    sim.song.tracks[1].solo = True
    stamp = b.fingerprint()
    r = call("finish_check")
    assert len(r["open_points"]["ducking"]) == 4
    assert r["open_points"]["soloed"] == [sim.song.tracks[1].name]
    assert "save_remix" in r["open_points"]["unsaved"]
    assert r["style"].endswith("- Sub") and b.fingerprint() == stamp


def test_save_from_start(closing):
    b, sim, call, _, _ = closing
    sim.song.current_song_time = 133.8
    call("save_remix")
    assert sim.song.current_song_time == 133.8
    call("save_remix", from_start=True)
    assert sim.song.current_song_time == 0


def test_note_errors_name_every_clash():
    def note(p, t, d):
        return dict(pitch=p, velocity=80, start_time=t, duration=d)

    held = [
        note(62, 11.5, 3.5),
        note(62, 14, 0.75),
        note(69, 0, 3.25),
        note(69, 2.5, 0.45),
    ]
    with pytest.raises(RuntimeError) as e:
        edits.phrase([*held, note(60, 31, 2)], 32)
    text = str(e.value)
    assert "D3 (62) at beat 14 starts before the one at 11.5 ends (15)" in text
    assert "A3 (69) at beat 2.5 starts before the one at 0 ends (3.25)" in text
    assert "C3 (60) at beat 31 ends at 33, past the clip's 32" in text
    edits.phrase([note(62, 0, 1), note(62, 1, 1), note(64, 0, 32)], 32)
    with pytest.raises(RuntimeError, match="and 4 more"):
        edits.phrase([note(60, 0, 1)] * 11, 32)


@pytest.mark.parametrize(
    "args,message",
    [
        (dict(bars=88), "1 to 16 bars at a time, got 88"),
        (dict(bars=1, bar=0), "counts from 1"),
        (dict(bars=1, tail=20), "0 to 16 beats, got 20"),
        (dict(bars=16, bpm=40), "lasts 96 s"),
    ],
)
def test_range_errors_say_what_is_allowed(args, message):
    with pytest.raises(RuntimeError, match=message):
        listening.Range(**{"bar": 1, "bpm": 160, **args})


def test_tail_is_counted_and_played(tmp_path, monkeypatch):
    report = dict(
        requested_beats=[0, 32],
        capture_beats=[0, 36],
        requested_frames=[0, 48000 * 12],
        rate=48000,
        capture_seconds=15,
        requested=dict(peak=0.1, at_full_scale=0, rms_dbfs=[-20, -20]),
    )
    take = dict(directory=str(tmp_path / "take" / "audio"), report=report)
    assert efficient.take_summary(take)["tail_s"] == 1.5
    report["capture_beats"] = [0, 32]
    assert "tail_s" not in efficient.take_summary(take)
    report["capture_beats"] = [0, 36]
    asked = []

    async def listen(*a):
        return take

    async def hear(_, **kw):
        asked.append(kw["file"])
        return []

    monkeypatch.setattr(api, "listen", listen)
    monkeypatch.setattr(api, "hear", hear)
    asyncio.run(api.listen_preview("s", 1, 8, tail=4))
    assert asked == ["with-tail.wav"]


def test_an_update_under_a_running_server_is_noticed(session, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "code"
    folder.mkdir()
    (folder / "a.py").write_bytes(b"x = 1\n")
    first = efficient.build(folder)
    (folder / "test_a.py").write_text("ignored")
    (folder / "a.py").write_bytes(b"x = 1\r\n")
    assert efficient.build(folder) == first
    monkeypatch.setattr(api, "RUNS", tmp_path)
    monkeypatch.setattr(api, "HERE", folder)
    monkeypatch.setattr(api, "BUILD", first)
    assert "restart_needed" not in asyncio.run(api.remix_status())
    (folder / "a.py").write_text("x = 2\n")
    assert "quit" in asyncio.run(api.remix_status())["restart_needed"]


def test_inspecting_a_track_shows_its_level(session):  # noqa: F811
    b, _, _ = session
    info = track_ops.inspect_track(b, 1)
    assert "dB" in str(info["volume"]) and "pan" in info
