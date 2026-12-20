"""An original eight-bar, 120 BPM fixture. One editable Simpler lane per instrument."""

import numpy as np
import soundfile as sf
import mido
from blind import voice, SR
from listening import require, save, excerpt
import time


def materials():
    t = np.arange(SR * 2) / SR

    def tone(hz):
        return np.sin(2 * np.pi * hz * t)

    keys = sum(
        g * tone(261.62556 * h) * np.exp(-d * t)
        for h, g, d in [
            (1, 0.11, 2.8),
            (2, 0.039, 4),
            (3, 0.025, 10),
            (4.01, 0.023, 14),
        ]
    )
    env = np.minimum(t * 200, 1) * np.minimum((2 - t) * 20, 1)
    return {
        "Pulse": voice("kick") * 0.8,
        "Rim": voice("snare") * 0.86,
        "Air": voice("hat") * 0.88,
        "Low": env
        * (tone(65.406) * 0.19 + tone(130.813) * 0.062 + tone(196.22) * 0.034)
        * np.exp(-1.65 * t),
        "Glass": keys * env,
    }


def score():
    lanes = {k: [] for k in ("Pulse", "Rim", "Air", "Low", "Glass")}

    def hit(k, b, v=100, p=60, d=0.46):
        lanes[k].append(dict(start_time=b, velocity=v, pitch=p, duration=d))

    chords = [[60, 64, 67, 71], [59, 62, 66, 69], [57, 60, 64, 67], [56, 62, 64, 71]]
    for i in range(8):
        b = 4 * i
        root = [65, 64, 62, 59][i % 4]
        for offset in [0, 1.75, 2.5] if i % 2 == 0 else [0, 2, 2.75]:
            hit("Pulse", b + offset, 114 if offset == 0 else 98)
        for offset in [1, 3]:
            hit("Rim", b + offset, 108 if offset == 1 else 115)
        for j in range(8):
            hit("Air", b + j / 2 + 0.041 * (j % 2), [63, 86, 54, 77][j % 4], 60, 0.19)
        for pos, shift, d in [
            (0, 0, 1.45),
            (1.75, 7, 0.32),
            (2.5, 0, 0.78),
            (3.58, 12, 0.28),
        ]:
            hit("Low", b + pos, 102, root + shift, d)
        for j, n in enumerate(chords[i % 4]):
            hit("Glass", b + 0.008 * j, 94, n, 1.24)
            hit("Glass", b + 1.54 + 0.008 * j, 78, n, 0.38)
        for j, n in enumerate(([76, 79, 83] if i % 2 == 0 else [76, 74, 71])):
            hit("Glass", b + 2.5 + j * 0.5, 94 - j * 6, n, 0.36)
    return lanes


def create(folder):
    folder.mkdir(parents=True, exist_ok=False)
    midi = mido.MidiFile(ticks_per_beat=480)
    specs = []
    for ch, (name, wave) in enumerate(materials().items()):
        path = (folder / (name + ".wav")).resolve()
        sf.write(path, wave, SR, subtype="PCM_24")
        notes = score()[name]
        specs.append(
            dict(
                name="Study " + name,
                instrument=dict(sample_path=str(path), warping=False),
                clips=[dict(name=name, start=0, length=32, notes=notes)],
            )
        )
        track = mido.MidiTrack()
        midi.tracks.append(track)
        track.append(mido.MetaMessage("track_name", name=name))
        if not ch:
            track.append(mido.MetaMessage("set_tempo", tempo=500000))
        events = []
        for n in notes:
            tick = round(n["start_time"] * 480)
            events.extend(
                [
                    (tick, n["velocity"], n["pitch"]),
                    (tick + round(n["duration"] * 480), 0, n["pitch"]),
                ]
            )
        last = 0
        for tick, v, p in sorted(events):
            track.append(
                mido.Message(
                    "note_on" if v else "note_off",
                    channel=ch,
                    note=p,
                    velocity=v,
                    time=tick - last,
                )
            )
            last = tick
        track.append(mido.MetaMessage("end_of_track", time=32 * 480 - last))
    midi.save(folder / "Study.mid")
    return specs


async def build(b, folder):
    from bridge import check_copy

    s = b.song()
    check_copy(s, b.expected)
    require(
        s["tempo"] == 120
        and (s["signature_numerator"], s["signature_denominator"]) == (4, 4),
        "Start the fixture on a fresh 120 BPM 4/4 Set",
    )
    state = b.inspect()
    require(
        all(not t["clips"] for t in state["tracks"]),
        "Demo requires an empty Arrangement",
    )
    specs = create(folder)
    save(folder / "initial.json", state)
    save(folder / "plan.json", specs)
    result = await b.tool("build_tracks", tracks=specs, replace=False, sample_wait_s=1)
    save(folder / "built.json", result)
    tracks = b.get("live_set tracks", "name")
    require(
        [t["name"] for t in tracks[-5:]] == [v["name"] for v in specs],
        str(result)[:900],
    )
    indices = {}
    for i, spec in enumerate(specs, len(tracks) - 5):
        raw = b.notes(i, 0)
        require(
            len(raw["notes"]) == len(spec["clips"][0]["notes"])
            and raw["clip"]["start_time"] == 0
            and raw["clip"]["end_time"] == 32,
            "Clip mismatch",
        )
        sample = b.get(f"live_set tracks {i} devices 0 sample", "file_path")
        from pathlib import Path

        require(
            Path(sample["file_path"]).samefile(spec["instrument"]["sample_path"]),
            "Wrong Simpler sample",
        )
        indices[spec["name"][6:]] = i
    return indices


def synthesize(b, indices, folder):
    from scipy.signal import resample

    """Offline listening only. Read the actual simulator MIDI through the protocol."""
    t = time.monotonic()
    stereo = np.zeros((16 * SR, 2))
    for k, i in indices.items():
        mono = np.zeros(len(stereo))
        sample, rate = sf.read(folder / (k + ".wav"))
        pitches = {}
        for n in b.notes(i, 0)["notes"]:
            if n["mute"]:
                continue
            p = n["pitch"]
            if p not in pitches:
                pitches[p] = resample(sample, round(len(sample) * 2 ** ((60 - p) / 12)))
            offset = round(n["start_time"] * SR / 2)
            part = pitches[p][
                : min(round(n["duration"] * SR / 2), len(mono) - offset)
            ].copy()
            fade = min(len(part), 300)
            part[-fade:] *= np.linspace(1, 0, fade)
            mono[offset : offset + len(part)] += part * n["velocity"] / 110
        stereo += mono[:, None] * ([0.9, 0.7] if k == "Air" else [0.88, 0.88])
        if k in ("Glass", "Rim"):
            for tap in range(1, 5):
                lag = round(0.375 * tap * SR)
                stereo[lag:, tap % 2] += (
                    mono[:-lag] * (0.30**tap) * (0.55 if k == "Rim" else 1)
                )
    return stereo, time.monotonic() - t


def render(b, indices, folder, dest, span):
    stereo, elapsed = synthesize(b, indices, folder)
    raw = dest.with_suffix(".wav")
    require(not raw.exists(), "Use a new run folder")
    sf.write(
        raw,
        stereo[round(span.first * SR / 2) : round((span.end + span.tail) * SR / 2)],
        SR,
        subtype="FLOAT",
    )
    return excerpt(raw, span, dest, span.first, elapsed, "simulator + local synth")
