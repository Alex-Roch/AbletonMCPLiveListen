"""Batch stereo context checks using a temporary, last-in-chain Main rack."""

import asyncio
import time
import zlib
import uuid
import hashlib
import struct
from MCP_Server.extended_tools import op_set, op_call
from pathlib import Path
import anyio
import numpy as np
import soundfile as sf
from bridge import check_copy, path_for
from listening import CheckFailed, require, save, excerpt, ready
import serum_rack

TEMPLATE = (
    serum_rack.TEMPLATE.parents[2]
    / "Audio Effect Racks/Amp Simulation/Basic Bass Amp.adg"
)
SHELL = "ab6056cf8732af549bd694cadbe0510494dcfa9cfdf7dee659829e9feb70ecd8"
UID = "4d656c64-6170-726f-4d52-65634d526563"
MAIN = "live_set master_track"
TITLE = "Glass Steps MRecorder"

PLUGIN = Path("C:/Program Files/Common Files/VST3/MeldaProduction/Tools/MRecorder.vst3")
BUILD = "f1679c1508396c9d22b2dc55cc6a400439f50b7d59c21d3523bad062706b4ae0"


def rack_bytes(directory):
    require(
        PLUGIN.is_file() and serum_rack.sha(PLUGIN.read_bytes()) == BUILD,
        "Unsupported MRecorder VST3 version",
    )
    data = TEMPLATE.read_bytes()
    require(serum_rack.sha(data) == SHELL, "Unexpected Audio Effect Rack layout")
    # Local MRecorder 17.07 state. All other controls retain plug-in defaults.
    require(
        directory.is_absolute()
        and str(directory).isascii()
        and len(str(directory)) <= 210
        and directory.resolve() == directory
        and directory.is_dir(),
        "Use a short local directory",
    )
    settings = (
        b"\0MBXXMRecordersettings\0A#\x001\x01A#Path\x00s"
        + str(directory).encode("ascii")
        + b"\0A#Filename\0sGlassSteps\0A#FilenamePostfix\x001\x01A#Record\x001\x01A#PauseWhenPlaybackDisabled\x001\x01A#RestartWhenPlaybackStarts\x001\x01AVersion\x004\x00\x07\x11\x00~"
    )
    state = zlib.compress(settings, 9)
    return serum_rack.vst_rack(data, TITLE, UID, state, state, effect=True)


def chain(b):
    return b.get(MAIN + " devices", "name class_name")


def clean_output(b):
    params = b.read_many(
        [
            (MAIN + " mixer_device " + p, "value automation_state")
            for p in ("volume", "panning")
        ]
    )
    require(
        all(
            x["automation_state"] == 0 and abs(x["value"] - target) < 1e-6
            for x, target in zip(params, (0.85, 0), strict=True)
        ),
        "Use resampling for a non-unity or automated Main mixer",
    )


class Tap:
    def __init__(self, b):
        self.b = b
        self.before = b.state()
        check_copy(self.before["song"], b.expected)
        self.fingerprint = b.fingerprint()
        self.original = chain(b)
        require(
            not any(
                TITLE in d["name"] or d["name"] == "MRecorder" for d in self.original
            ),
            "Existing recorder on Main",
        )
        self.rack = None
        self.device = None

    def stopped(self):
        s = self.b.song()
        check_copy(s, self.b.expected)
        require(s["$id"] == self.before["song"]["$id"], "Changed Live Set")

    async def attach(self, path, expected):
        b = self.b
        self.stopped()
        clean_output(b)
        item = await serum_rack.find(b, path)
        self.stopped()
        require(
            chain(b) == self.original
            and path.resolve() == path
            and path.read_bytes() == expected,
            "Main or rack changed",
        )
        with anyio.CancelScope(shield=True):
            try:
                result = await b.tool("browser_load", track="master", item=item)
            finally:
                # A timeout can occur after insertion. Recover only our exact rack.
                now = chain(b)
                if (
                    len(now) == len(self.original) + 1
                    and now[:-1] == self.original
                    and now[-1]["name"] == path.stem
                    and now[-1]["class_name"] == "AudioEffectGroupDevice"
                ):
                    self.rack = now[-1]
            require(self.rack is not None, "Unexpected Main chain")
            require(result.get("loaded") == path.name, "Wrong browser result")
            nodes = b.get(
                f"id {self.rack['$id']} chains 0 devices", "name class_name is_active"
            )
            require(
                len(nodes) == 1
                and nodes[0]["name"] == "MRecorder"
                and nodes[0]["is_active"] is True,
                "No active MRecorder",
            )
            self.device = nodes[0]["$id"]
            volume = b.get(
                f"id {self.rack['$id']} chains 0 mixer_device volume",
                "value automation_state is_enabled",
            )
            require(
                volume["is_enabled"] is True
                and volume["automation_state"] == 0
                and abs(volume["value"] - 0.85) < 1e-6,
                "Recorder rack is not at unity",
            )
            return self.device

    async def play(self, span, directory, *, prime=False):
        b = self.b
        self.stopped()
        song = self.before["song"]
        clean_output(b)
        first = span.first
        end = span.end + span.tail
        if prime:
            # The first playback after insertion sometimes loses one audio
            # buffer at frame 4096. Sacrifice that file beyond the Arrangement.
            timeline = b.get("live_set", "last_event_time song_length")
            first = timeline["last_event_time"] + 4
            end = first + 1.1 * span.bpm / 60
            require(end < timeline["song_length"], "No room to prime the recorder")
        # The timestamp has one-second precision. The first take may reuse
        # the empty RIFF header created on insertion within the same second.
        prior = {p for p in directory.glob("*.wav") if p.stat().st_size > 84}
        preview = None
        start = [
            op_set("live_set", k, v)
            for k, v in (
                ("metronome", False),
                ("loop", False),
                ("start_time", first),
            )
        ]
        start.append(op_call("live_set", "start_playing"))
        stop = [op_call("live_set", "stop_playing")] + [
            op_set("live_set", k, song[k])
            for k in ("loop", "start_time", "current_song_time", "metronome")
        ]
        require(chain(b) == self.original + [self.rack], "Recorder moved")
        deadline = time.monotonic() + span.seconds(end - first) + 3
        started = False
        try:
            result = b.send_command("batch", dict(commands=start))
            started = not result["failed"]
            require(started, "Playback start failed")
            while True:
                await asyncio.sleep(0.05)
                s = b.song()
                require(
                    s["$id"] == song["$id"]
                    and s["record_mode"] is False
                    and s["session_record"] is False
                    and s["is_playing"] is True
                    and time.monotonic() < deadline,
                    "Interrupted playback",
                )
                require(
                    abs(s["tempo"] - span.bpm) < 0.001
                    and abs(s["start_time"] - first) < 0.001
                    and not s["back_to_arranger"]
                    and not s["loop"],
                    "Transport or tempo changed",
                )
                # Avoid opening the writer's file during its initial buffers.
                if (
                    preview is None
                    and span.seconds(s["current_song_time"] - first) >= 0.5
                ):
                    preview = stream_head(directory, prior)
                if s["current_song_time"] >= end:
                    break
        finally:
            with anyio.CancelScope(shield=True):
                s = b.song()
                require(
                    path_for(s) == b.expected
                    and s["$id"] == song["$id"]
                    and s["record_mode"] is False
                    and s["session_record"] is False,
                    "Set changed or recording started. Leave transport alone.",
                )
                require(started or not s["is_playing"], "Unowned playback")
                result = b.client.send_command(
                    "batch", dict(commands=stop, stop_on_error=False)
                )
                require(not result["failed"], "Transport restore failed")
                # The transport can report the old cursor for one update.
                for _ in range(10):
                    if (
                        abs(b.song()["current_song_time"] - song["current_song_time"])
                        < 0.001
                    ):
                        break
                    await asyncio.sleep(0.02)

        require(preview, "No readable MRecorder stream. Use resampling.")
        return preview

    def remove(self):
        self.stopped()
        b = self.b
        if self.rack:
            require(
                chain(b) == self.original + [self.rack],
                "Main chain changed, inspect before removal",
            )
            b.send_command(
                "lom_call",
                dict(path=MAIN, method="delete_device", args=[len(self.original)]),
            )
            self.rack = None
        b.verify_restore(self.before)
        require(
            chain(b) == self.original and b.fingerprint() == self.fingerprint,
            "Main state changed",
        )


def stream_head(directory, prior):
    # Read a PCM prefix during playback. RIFF sizes become valid only on close.
    paths = {p for p in directory.glob("*.wav") if p.stat().st_size >= 4180} - prior
    require(len(paths) <= 1, "Ambiguous MRecorder stream")
    if not paths:
        return None
    path = paths.pop()
    require(
        path.resolve() == path
        and path.stat().st_nlink == 1
        and path.name.startswith("GlassSteps"),
        "Unexpected stream path",
    )
    with path.open("rb") as f:
        head = f.read(84 + 4096)
    if len(head) < 4180:
        return None
    require(
        head[:4] == b"RIFF"
        and head[8:12] == b"WAVE"
        and head[52:56] == b"fmt "
        and head[76:80] == b"data"
        and struct.unpack_from("<HH", head, 60) == (3, 2)
        and struct.unpack_from("<HH", head, 72) == (8, 32),
        "Expected stereo float stream",
    )
    return path, hashlib.sha256(head[84:]).digest()


class BufferLoss(CheckFailed):
    """A suspected splice needs a fresh take through Live."""


def check_boundaries(path):
    """Reject isolated sample jumps at possible audio buffer boundaries.

    An outlier in the second difference suggests a splice. This is a
    conservative click detector, not a guarantee of sample accuracy.
    """
    for block in sf.blocks(path, blocksize=65536 + 128, overlap=128, always_2d=True):
        if len(block) < 130:
            continue
        delta = np.max(np.abs(np.diff(block, n=2, axis=0)), axis=1)
        i = np.arange(64, len(delta) - 64, 64)
        spike = np.maximum(delta[i - 2], delta[i - 1])
        hits = i[spike > 0.002]
        if hits.size:
            windows = np.lib.stride_tricks.sliding_window_view(delta, 128)[hits - 64]
            neighbors = np.maximum(
                windows[:, :62].max(axis=1), windows[:, 64:].max(axis=1)
            )
            if not np.all(spike[spike > 0.002] <= 10 * (neighbors + 1e-6)):
                raise BufferLoss("Possible MRecorder buffer loss")


def finalize(b, span, preview, elapsed, info=None):
    path, digest = preview
    info = info or ready(path)
    require(
        info.subtype == "FLOAT"
        and info.channels == 2
        and info.duration < span.seconds(span.length) + 0.6,
        "Unexpected MRecorder length or format",
    )
    with path.open("rb") as f:
        f.seek(84)
        require(
            hashlib.sha256(f.read(4096)).digest() == digest,
            "Stream and final WAV differ",
        )
    check_boundaries(path)
    run = b.folder / uuid.uuid4().hex
    report = excerpt(
        path, span, run / "audio", span.first, elapsed, "MRecorder", verified=info
    )
    return dict(directory=str(run / "audio"), report=report)


async def stream(b, spans):
    require(1 <= len(spans) <= 8, "Use one to eight passages")
    require(
        all(s.seconds(s.length) >= 1.1 for s in spans),
        "Use at least 1.1 seconds per passage",
    )
    seconds = sum(s.seconds(s.length) for s in spans)
    require(seconds <= 120, "Use at most two minutes per batch")
    used = sum(
        p.stat().st_size
        for p in b.budget_files()
        if p.is_file() and p.suffix.lower() in (".wav", ".aif", ".aiff", ".flac")
    )
    # One raw file per passage, trimmed selection and optional tail copy.
    copies = sum(
        s.seconds(s.end - s.start)
        + (s.seconds(s.end + s.tail - s.start) if s.tail else 0)
        for s in spans
    )
    require(
        used + (seconds + len(spans) * 2 + copies + 5) * 192000 * 8 <= 512 * 1024**2,
        "Audio budget reached",
    )
    begin = time.monotonic()
    t = Tap(b)
    b.mix_cache = b.candidate = None
    folder = b.folder / uuid.uuid4().hex
    folder.mkdir()
    save(folder / "before.json", t.before)
    data = rack_bytes(folder)
    path = serum_rack.write_rack(b.expected.parent, TITLE, data)
    previews = []
    try:
        await t.attach(path, data)
        await asyncio.sleep(0.25)
        prime_path, _ = await t.play(spans[0], folder, prime=True)
        save(folder / "warmup.json", {"excluded": prime_path.name})
        setup = time.monotonic() - begin
        for span in spans:
            now = time.monotonic()
            head = await t.play(span, folder)
            previews.append((span, head, time.monotonic() - now))
    finally:
        with anyio.CancelScope(shield=True):
            try:
                t.remove()
                save(folder / "after.json", b.state())
            finally:
                # Only the generated preset, never the recording or user content.
                if (
                    path.resolve() == path
                    and path.is_file()
                    and path.stat().st_nlink == 1
                    and path.read_bytes() == data
                ):
                    path.unlink()
    # Wait for all closed headers together, then decode one at a time.
    infos = await asyncio.gather(
        *(asyncio.to_thread(ready, head[0]) for _, head, _ in previews)
    )
    takes = []
    for row, info in zip(previews, infos, strict=True):
        try:
            take = finalize(b, *row, info)
        except BufferLoss:
            # The recorder has been removed and the original state verified.
            # Only splice warnings can trigger this explicit fallback.
            span, (raw, _), _ = row
            t.stopped()
            require(b.fingerprint() == t.fingerprint, "Changed before resampling")
            save(
                raw.with_suffix(".rejected.json"),
                dict(reason="possible buffer loss", bar=span.bar),
            )
            take = await b.capture(span.bar, span.bars, span.pre, span.tail)
            require(b.fingerprint() == t.fingerprint, "Changed during resampling")
        takes.append(take)
    return dict(
        takes=takes,
        setup_s=round(setup, 3),
        elapsed_s=round(time.monotonic() - begin, 3),
    )
