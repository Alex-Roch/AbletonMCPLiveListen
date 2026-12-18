import xml.etree.ElementTree as ET
import pytest
from listening import Range
import expression as ex
import note_edits


DATA = b"""<Ableton><LiveSet><Tracks><MidiTrack><DeviceChain><MainSequencer>
<MidiControllers><ControllerTargets.0 Id="432"/></MidiControllers>
<ClipTimeable><ArrangerAutomation><Events><MidiClip>
<CurrentStart Value="4"/><CurrentEnd Value="8"/>
<Envelopes><Envelopes/></Envelopes><Notes>
<KeyTracks><KeyTrack><Notes><MidiNoteEvent NoteId="5" Time="0.25" Duration="1"/></Notes></KeyTrack></KeyTracks>
<PerNoteEventStore><EventLists><PerNoteEventList Id="8" NoteId="7" CC="74"><Events/></PerNoteEventList></EventLists></PerNoteEventStore>
</Notes></MidiClip></Events></ArrangerAutomation></ClipTimeable>
</MainSequencer></DeviceChain></MidiTrack></Tracks></LiveSet></Ableton>"""


def patch(kind="pitch", v=3, note=5, data=DATA, bar=2):
    spec = dict(
        track=0,
        clip=0,
        note_id=note,
        dimension=kind,
        points=[
            dict(time=0, value=0),
            dict(time=0.4, value=v),
            dict(time=0.9, value=0),
        ],
    )
    return ex.patch(data, ET.fromstring(data), spec, Range(bar, 1, 120))


@pytest.mark.parametrize(
    "kind,cc,value,expected",
    [("pitch", "-2", 3, 512), ("pressure", "-1", 1, 127), ("slide", "74", 0.5, 63.5)],
)
def test_mpe(kind, cc, value, expected):
    result = patch(kind, value)
    old, new = ET.fromstring(result).findall(".//PerNoteEventList")
    assert old.get("NoteId") == "7"
    assert new.attrib == dict(Id="9", NoteId="5", CC=cc)
    assert float(new.find("Events")[1].get("Value")) == expected
    assert ex.curves(ET.fromstring(result), 0, 0)[-1]["points"][1][
        "value"
    ] == pytest.approx(value)
    with pytest.raises(RuntimeError, match="protected"):
        patch(kind, value, data=result)


def test_bend():
    out = patch("bend", -1, None)
    root = ET.fromstring(out)
    assert root.find(".//PointeeId").get("Value") == "432"
    assert float(root.findall(".//FloatEvent")[2].get("Value")) == -8192
    assert ex.curves(root, 0, 0)[0]["points"][1]["value"] == -1
    assert out.split(b"<Notes>")[1:] == DATA.split(b"<Notes>")[1:]
    with pytest.raises(RuntimeError):
        patch("bend", 1, None, out)


@pytest.mark.parametrize(
    "args",
    [
        dict(v=49),
        dict(v=float("nan")),
        dict(note=3),
        dict(bar=1),
        dict(kind="pressure", v=-1),
        dict(kind="bend", v=0),
    ],
)
def test_bad_curve(args):
    with pytest.raises(RuntimeError):
        patch(**args)


def test_ramp():
    source = dict(
        notes=[
            dict(note_id=i, start_time=t, velocity=35, mute=False)
            for i, t in enumerate([0, 0.25, 0.25, 1])
        ]
    )
    changes = note_edits.ramp(source, [2, 1, 3, 0], 60, 100)
    assert [n["velocity"] for n in changes] == [60, 70, 70, 100]
    for ids in [[1, 2], [0, 0], [0, 9]]:
        with pytest.raises(RuntimeError):
            note_edits.ramp(source, ids, 90, 30)
