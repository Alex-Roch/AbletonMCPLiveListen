"""Guarded stdio MCP entry point and local command line. One Live socket per process."""
# ruff: noqa: E402
# The pinned import path and no-auto-install setting must precede upstream imports.

import argparse
import favorites
import asyncio
import base64
import hashlib
import json
import os
import shutil
import time
import soundfile as sf
from pathlib import Path
import sys
import uuid
from contextlib import asynccontextmanager

HERE = Path(__file__).resolve().parent
WORK = HERE.parent / "work"
UP = WORK / "upstream"
sys.path.insert(0, str(UP))
os.environ.update(
    ABLETON_HOST="127.0.0.1",
    ABLETON_MCP_SKIP_SCRIPT_INSTALL="1",
    ABLETON_MCP_PROFILE="full",
)
from mcp.types import AudioContent, TextContent
from MCP_Server import doctor, connection
from bridge import Bridge, check_copy, path_for
from listening import require, save, resampled, encode_previews
from cycle import audition, decide
from groove import build
import checks
import edits
import track_ops
import note_edits
import plugins
import presets
import serum_design as serum
import serum_modules
import serum_import as serum_io
import efficient
import retention
import tap
import audio_clips
import measure as measuring
import mixing
import samplers
import handover
import songmap
import sounds
import styling
import versions
import live_files
from live_files import clean_window
import expression
import composition
from composition import NotePatch, Notes
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

PROGRAM = "Ableton MCP Live Listen (AMLL)"
RUNS = Path(
    os.getenv("AMLL_RUNS") or os.getenv("GLASS_STEPS_RUNS", str(WORK / "sessions"))
)
BUILD = efficient.build(HERE)
client = None
lock = asyncio.Lock()


def live():
    global client
    if client is None or not client.client.sock:
        client = Bridge()
    return client


def close():
    global client
    if client:
        client.close()
    client = None


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def reserve(source=None, duplicate=None, *, initial_hash=None):
    token = uuid.uuid4().hex
    parent = RUNS / token
    parent.mkdir(parents=True, exist_ok=False)
    record = dict(token=token)
    if source:
        record.update(source=str(source), source_sha256=checksum(source))
    if duplicate:
        record["duplicate"] = str(duplicate)
    if initial_hash:
        require(record["source_sha256"] == initial_hash, "Source changed during copy")
        record["initial_hash"] = initial_hash
    stem = ("Remix-" if source else "Study-") + token[:8]
    record["stem"] = stem
    save(parent / "reservation.json", record)
    return dict(
        session=token,
        save_as=str(duplicate or parent / (stem + ".als")),
        source=record.get("source"),
    )


def reservation(session):
    token = uuid.UUID(session).hex
    parent = RUNS / token
    require(parent.resolve() == parent, "Invalid reservation")
    record = json.loads((parent / "reservation.json").read_text())
    require(record["token"] == token, "Invalid reservation")
    stem = ("Remix-" if record.get("source") else "Study-") + token[:8]
    paths = [parent / (stem + " Project") / (stem + ".als"), parent / (stem + ".als")]
    if record.get("duplicate"):
        paths = [Path(record["duplicate"])]
    candidates = [p for p in paths if p.is_file() and p.resolve() == p]
    require(len(candidates) == 1, "Save As to the reserved destination first")
    return parent, record, candidates[0]


def bind(b, session):
    parent, record, base = reservation(session)
    b.external_copy = bool(record.get("duplicate"))
    b.folder = parent / "evidence"
    song = b.song()
    active = path_for(song)
    if active != b.expected:
        b.mix_cache = b.candidate = None
    b.expected = versions.recognize(b.folder, base, active)
    check_copy(song, b.expected)
    if record.get("source"):
        original = Path(record["source"])
        require(
            not original.samefile(b.expected)
            and checksum(original) == record["source_sha256"],
            "Original changed since Save As. Inspect the Set before continuing.",
        )
    require(b.folder.resolve() == b.folder, "Linked evidence directory refused")
    if record.get("initial_hash"):
        verified = parent / "opened.json"
        if not verified.exists():
            require(
                active == base and checksum(active) == record["initial_hash"],
                "Remix changed before first verification. Inspect both files.",
            )
            save(verified, dict(copy=str(active), sha256=record["initial_hash"]))
        require(
            json.loads(verified.read_text(encoding="utf8"))
            == dict(copy=str(base), sha256=record["initial_hash"]),
            "Invalid first-open receipt",
        )
    b.folder.mkdir(exist_ok=True)
    return b


@asynccontextmanager
async def life(server):
    try:
        yield {}
    finally:
        close()


app = efficient.CompactServer(
    PROGRAM,
    lifespan=life,
    instructions=(
        "Start with remix_status(overview=true). session defaults to the open verified copy. Never record, edit or save the original. Reuse verified copies. "
        "For remix requests on a saved original, use prepare_remix then recheck remix_status. For an explicit user duplicate use register_copy. For unsaved work use new_destination and Live Save As. "
        "Follow the style returned by status as the owner's lasting preferences, below this chat's request and never above safety rules. "
        "Resume via project_recap. Prefer direct tools and favorites. MIDI rows=[pitch,start_time,duration,velocity]. "
        "For writing songs use compose_batch to build editable Live MIDI, drum grids, copied sections, tracks and controls. Dry run, then send request_id and revision alone, or apply=true. Listen after each idea. Use mode=mix for grouped A/B. Prefer project sounds, stock devices, Simpler and Drum Rack. Disclose any rendered fallback first. "
        "Listen to 8 bars first, then 1–2 for tweaks or 4 for phrases. reuse=true only for exclusive stable work without outside changes. "
        "Use brief parameter pages and repeat reads with since=revision. Hear A/B via hear(session,ticket=...) before decision. Revert ambiguous edits. Report measurements only without audio. Use save_remix before saved targets. Stages open the candidate automatically. Compare, hear and decide. Save only the verified copy."
    ),
)


def reservations():
    for p in RUNS.glob("*/reservation.json"):
        record = json.loads(p.read_text(encoding="utf8"))
        require(record["token"] == p.parent.name, "Invalid reservation")
        yield record


def session_for(current):
    if current.is_relative_to(RUNS):
        return current.relative_to(RUNS).parts[0]
    for record in reservations():
        if "duplicate" not in record:
            continue
        base = Path(record["duplicate"])
        token = record["token"]
        if current == base or (
            current.parent == base.parent
            and current.stem.startswith("Automation-")
            and (
                RUNS / token / "evidence" / (current.stem[11:] + "-stage.json")
            ).is_file()
        ):
            return token
    return ""


async def open_session():
    """Only finds the ID. Every tool still binds and checks that copy itself."""
    async with lock:
        song = live().song()
        token = session_for(path_for(song)) if song.get("file_path") else ""
    require(token, "The open Set is not a registered copy. Start with remix_status.")
    return token


app.open_session = open_session


def ready_source(b, src):
    song = b.song()
    check_copy(song, src)
    require(
        Path(song["file_path"]) == src
        and not src.is_relative_to(RUNS)
        and not session_for(src),
        "Use an original saved Set outside managed sessions",
    )
    clean_window(src)


@app.tool()
async def prepare_remix() -> dict:
    """For a remix request, duplicate the clean stopped original beside itself and ask Windows to open it. Verify with remix_status before work. Switching Sets clears Undo."""
    async with lock:
        b = live()
        src = path_for(b.song())
        ready_source(b, src)
        initial = checksum(src)
        for r in reservations():
            if (
                r.get("initial_hash") == initial
                and Path(r["source"]) == src
                and not (RUNS / r["token"] / "opened.json").exists()
            ):
                dest = Path(r["duplicate"])
                if (
                    dest.parent == src.parent
                    and dest.suffix.lower() == ".als"
                    and dest.resolve() == dest
                    and dest.is_file()
                    and dest.stat().st_nlink == 1
                    and not dest.samefile(src)
                    and checksum(dest) == initial
                ):
                    token = r["token"]
                    break
        else:
            dest = src.with_name(f"{src.stem} Remix-{uuid.uuid4().hex[:8]}.als")
            require(
                not session_for(dest)
                and all(
                    Path(r["source"]) != dest for r in reservations() if r.get("source")
                ),
                "Reserved path collision",
            )
            with src.open("rb") as source, dest.open("xb") as output:
                shutil.copyfileobj(source, output)
            require(
                dest.resolve() == dest
                and dest.stat().st_nlink == 1
                and checksum(dest) == initial,
                "Remix copy verification failed",
            )
            token = reserve(src, dest, initial_hash=initial)["session"]
        require(checksum(src) == initial, "Source changed during copy")
        ready_source(b, src)
        if await open_copy(token, dest, initial):
            return dict(
                session=token,
                verified_copy=str(dest),
                original=str(src),
                protected=False,
            )
        return dict(
            open_in_live=str(dest),
            protected=True,
            next_step="Wait for Live, then require remix_status with this exact path and protected=false. Never dismiss a save prompt.",
        )


async def open_copy(token, dest, digest):
    """Switch once and wait for the new Remote Script, without touching dialogs."""
    parent, _, base = reservation(token)
    versions.recognize(parent / "evidence", base, dest)
    require(
        dest.resolve(strict=True) == dest
        and dest.is_file()
        and dest.suffix.lower() == ".als"
        and dest.stat().st_nlink == 1
        and session_for(dest) == token
        and checksum(dest) == digest,
        "Unverified destination",
    )
    os.startfile(str(dest), "open")
    close()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        await asyncio.sleep(0.5)
        try:
            clean_window(dest)
            active = live()
            song = active.song()
        except (OSError, RuntimeError):
            close()
            continue
        if song.get("file_path") and path_for(song) == dest:
            bind(active, token)
            require(checksum(dest) == digest, "Destination changed on open")
            return active
    return None


@app.tool()
async def save_remix(session: str, from_start: bool = False) -> dict:
    """Save the stopped verified working copy in Live, including any unsaved work. No pending edits. Use before reading automation or expression targets. from_start=true puts playback at bar 1 first, for a finished song."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish the current audition before saving")
        if from_start:
            for field in ("current_song_time", "start_time"):
                edits.set_value(b, "live_set", 0.0, field)
        before = checksum(b.expected)
        digest = await live_files.checkpoint(b, before)
        bind(b, session)
        return dict(path=str(b.expected), set_sha=digest, changed=digest != before)


@app.tool()
async def song_map() -> dict:
    """The saved Set at a glance: sections with layers coming in and out (track indices), usual kick and snare beats and repeats, then each track's probable role, fader, bars and sound, and what ducks what. Read this before planning a remix."""
    async with lock:
        b = live()
        song = b.song()
        require(song.get("file_path"), "Save the Set in Live first")
        path = path_for(song)
        result = songmap.build(path, song["tempo"])
        if live_files.window(path)[2]:
            result["unsaved"] = "Newer changes are missing here. Save, then read again"
        return result


@app.tool()
async def finish_check(session: str) -> dict:
    """Read-only list of loose ends in the last save against the original: ducking, devices switched off, muted leftovers, layers missing from repeats, unclear names. Save first. Fix or explain each point, and check the returned style lines too."""
    async with lock:
        b = bind(live(), session)
        source = reservation(session)[1].get("source")
        require(source, "This copy has no original to compare with")
        dirty = live_files.window(b.expected)[2]
        found = handover.compare(handover.load(source), handover.load(b.expected))
        solo = [
            t["name"]
            for t in b.get("live_set tracks", "name solo")
            if t["solo"] is True
        ]
        if solo:
            found["soloed"] = solo
        if waiting := pending(b):
            found["pending"] = waiting
        if dirty:
            found["unsaved"] = "Newer changes are not in this check. Use save_remix"
        return dict(
            open_points=found,
            **styling.current(RUNS),
            next_step="Fix or explain each point. Then remove_retired if tracks are retired, and save_remix(from_start=true).",
        )


@app.tool()
async def remove_retired(session: str) -> dict:
    """At the end only: save, keep a complete version beside the copy, then delete tracks retired with compose_batch. Earlier tickets can't be rolled back afterwards."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish the current audition first")
        source = reservation(session)[1].get("source")
        require(source, "This copy has no original to compare with")
        result = await handover.remove(b, source, checksum)
        b.plans = None
        bind(b, session)
        return result


@app.tool()
async def register_copy(original: str, copy: str) -> dict:
    """Register an unopened-for-editing Explorer duplicate already open in Live. Require user-designated absolute paths, same folder and identical bytes. Never infer which is original."""
    async with lock:
        b = live()
        src, dest = Path(original), Path(copy)
        for path in (src, dest):
            require(
                path.is_absolute()
                and path.resolve() == path
                and path.is_file()
                and path.suffix.lower() == ".als"
                and not path.is_relative_to(RUNS),
                "Use ordinary absolute .als paths outside managed sessions",
            )
        check_copy(b.song(), dest)
        require(
            src.parent == dest.parent and not src.samefile(dest),
            "Use a separate sibling copy",
        )
        require(
            not session_for(src)
            and not session_for(dest)
            and all(
                Path(r["source"]) != dest for r in reservations() if r.get("source")
            ),
            "Already registered or protected",
        )
        require(
            checksum(src) == checksum(dest),
            "Duplicate must be byte-identical. Copy again before editing.",
        )
        result = reserve(src, dest)
        bind(b, result["session"])
        return dict(
            session=result["session"], verified_copy=str(dest), original=str(src)
        )


@app.tool()
async def remix_status(overview: bool = False) -> dict:
    """Read-only copy identity, protection and pending auditions. overview=true includes the track summary and the owner's style preferences."""
    async with lock:
        b = live()
        state = b.inspect() if overview else None
        s = state["song"] if state else b.song()
        # Re-checking identity is a workflow boundary, including after human intervention.
        b.mix_cache = b.candidate = None
        result = dict(
            song=s,
            protected=True,
            next_step="For a remix use prepare_remix on a clean saved source. For unsaved work use new_destination and Live Save As.",
        )
        if s.get("file_path"):
            current = path_for(s)
            token = session_for(current)
            if token:
                if len(token) == 32 and (RUNS / token / "reservation.json").is_file():
                    try:
                        bind(b, token)
                    except (ValueError, RuntimeError, OSError) as e:
                        result["reason"] = str(e)
                    else:
                        result.update(
                            protected=False,
                            session=token,
                            pending=pending(b),
                            next_step="Verified saved copy. Inspect and hear before editing.",
                        )
        if efficient.build(HERE) != BUILD:
            result["restart_needed"] = (
                "AMLL was updated after this session started. Ask the user to quit and "
                "reopen the agent app. Until then you are using the old version."
            )
        if state:
            result["build"] = BUILD
            result["overview"] = efficient.overview(
                state, b.get("live_set tracks", "is_frozen")
            )
            result.update(styling.current(RUNS))
        return result


@app.tool()
async def style(
    add: str | None = None, section: str | None = None, remove: str | None = None
) -> dict:
    """Read the owner's style.md, or change one line. Change it only when the owner states a lasting preference, then say what changed. section groups the new line, e.g. Names, Devices, Groove, Mix, Avoid. remove is a full existing line. Use both to replace. Song-specific notes go in project_recap."""
    return styling.update(RUNS, add, section, remove)


@app.tool()
async def inspect_set(
    devices: bool = False, detail: bool = False, track: int | None = None
) -> dict:
    """Overview with Arrangement counts and beat spans. Supply track for Session slots, freeze state, group members, clips, sends and routing. devices adds browser."""
    async with lock:
        b = live()
        if track is not None:
            return track_ops.inspect_track(b, track)
        result = b.inspect()
        if not detail:
            result = efficient.overview(result, b.get("live_set tracks", "is_frozen"))
        if devices:
            result["browser"] = {}
            for category in ("instruments", "audio_effects", "midi_effects"):
                tree = b.client.send_command(
                    "get_browser_tree", dict(category_type=category)
                )
                result["browser"][category] = [
                    child["name"]
                    for group in tree["categories"]
                    for child in group.get("children", [])
                ]
        return result


@app.tool()
async def project_recap(session: str, limit: int = 5, brief: str | None = None) -> dict:
    """Recent decisions and capture costs across this copy's versions. Optionally store a short local direction and next steps. History may differ from current Live state."""
    async with lock:
        b = bind(live(), session)
        return efficient.recap(b.folder, limit, brief)


@app.tool()
async def new_destination() -> dict:
    """Reserve a unique remix copy. Use Live Save As here. Recheck remix_status before any write."""
    async with lock:
        s = live().song()
        require(
            s.get("is_playing") is False
            and s.get("record_mode") is False
            and s.get("session_record") is False,
            "Recording or playing. Leave transport untouched.",
        )
        return reserve(path_for(s) if s.get("file_path") else None)


@app.tool()
async def study(session: str) -> dict:
    """Build the original fixture, only in a new empty disposable Arrangement at 120 BPM."""
    async with lock:
        b = bind(live(), session)
        require(
            b.expected.stem.startswith("Study-") and not pending(b), "Fresh study only"
        )
        ids = await build(b, b.expected.parent / "Samples" / "Study")
        send = f"live_set tracks {ids['Glass']} mixer_device sends 0"
        if (
            b.get("live_set return_tracks", "name")
            and b.get(send, "name value")["name"] == "A-Reverb"
        ):
            b.send_command("lom_set", dict(path=send, property="value", value=0.72))
            require(
                abs(b.get(send, "value")["value"] - 0.72) < 0.001, "Send did not change"
            )
        if not b.get("live_set master_track devices", "name"):
            await b.tool("add_device", track="master", device="Utility")
        return ids


@app.tool()
async def clip_notes(
    track: int,
    clip: int = 0,
    offset: int = 0,
    limit: int = 64,
    detail: bool = False,
    since: str | None = None,
) -> dict:
    """Paged notes with IDs. since=revision returns changed rows or a full page on reset. detail=true gives all notes."""
    async with lock:
        b = live()
        info = b.notes(track, clip)
        if detail:
            return info
        return dict(
            name=info["clip"]["name"],
            **efficient.page(
                b,
                ("notes", track, clip, info["clip"].get("$id")),
                info["notes"],
                "note_id pitch start_time duration velocity mute probability velocity_deviation release_velocity".split(),
                offset,
                limit,
                since,
            ),
        )


class Passage(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    bar: int = Field(ge=1)
    bars: int = Field(ge=1, le=16)
    pre: float = 1
    tail: float = 0


@app.tool()
async def stream_sections(session: str, sections: list[Passage]) -> dict:
    """Optional MRecorder context batch after Main devices, before unity Main fader. Suspect clicks trigger Live resampling. Stay hands off. Use 1–8 passages (pre in bars, tail in beats, minimum 1.1 s each, maximum 120 s total). Hear each take. Use listen for single takes, automated Main or critical alignment."""
    from listening import Range

    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish previous audition")
        s = b.song()
        spans = [
            Range(
                x.bar,
                x.bars,
                s["tempo"],
                (s["signature_numerator"], s["signature_denominator"]),
                x.pre,
                x.tail,
            )
            for x in sections
        ]
        result = await tap.stream(b, spans)
        result["takes"] = [
            dict(efficient.take_summary(t), route=t["report"]["mode"])
            for t in result["takes"]
        ]
        return result


@efficient.audition_tool(app)
async def listen(
    session: str, bar: int, bars: int, pre: float = 1, tail: float = 0
) -> dict:
    """Internal real-time recording in a stopped saved copy. Bar numbers start at 1, pre in bars, tail in beats."""
    async with lock:
        b = bind(live(), session)
        result = await efficient.baseline(b, bar, bars, pre, tail)
        if pending(b):
            return result
        summary = retention.rotate(b, context=result)
        return dict(result, cleanup=summary)


@app.tool()
async def compose_batch(
    session: str,
    request_id: str,
    operations: list[composition.Step] | None = None,
    intent: str = "",
    dry_run: bool = True,
    revision: str | None = None,
    mode: Literal["compose", "mix"] = "compose",
    bar: int = 1,
    bars: int = 2,
    apply: bool = False,
) -> dict:
    """Compose without recording or mix one A/B pair (bar,bars). Dry run holds the plan. Write it by calling with request_id and revision alone. apply=true checks and writes in one call. Put clones first. track is a zero-based pre-batch index, an earlier alias or a unique track name. Clone track/group with clips=all or empty and automation=preserve. session_clips defaults to clips. Frozen requires all. member_aliases maps new aliases to original child indices. Part uses instrument + alias or track. Bars 1-based. Notes [pitch,start,duration,velocity] in clip-relative quarter notes, or [[60,64,67],0,4,80] for a chord. Drums: grid={"36":"x...x...","42":"x.o.X.o."}, step in quarter notes, rows repeat to fill the clip. Cells 1-9 are velocity levels, vary adds small fixed velocity changes, swing delays every second step. copy repeats clips from bar..bar+bars-1 at to_bar, times in a row, on tracks (default all) into empty bars. Patch by note IDs. Controls take a name, with index if ambiguous, and raw value or display ("800 Hz"). Volume, pan and sends take raw numbers or text ("-6 dB", "25L"). Set tempo BPM (compose only), solo boolean. Listen after composing. Rollback via ticket in unchanged Set. retire mutes, greys and labels a replaced track or group. A new part takes group, so the group's ducking and effects reach it. effect Compressor takes sidechain (track) and tap: Post FX or a Drum Rack pad name. clear moves a section of a track to a muted (old) track. hits places audio one-shots on an existing audio track from a grid of x and ., using its usual sound, clip or path. swap gives a clone from this batch another instrument. Mix needs hear + decision."""
    async with lock:
        b = bind(live(), session)
        return await composition.run(
            b,
            operations,
            intent,
            request_id,
            revision,
            mode,
            bar,
            bars,
            dry_run,
            pending(b),
            apply,
        )


@efficient.audition_tool(app)
async def try_mute(
    session: str, track: int, clip: int, note_id: int, bar: int, bars: int, intent: str
) -> dict:
    """One reversible mute and two full mix takes. Audition the WAVs before calling decision."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish the previous decision first")
        return await audition(b, track, clip, note_id, bar, bars, intent)


@efficient.audition_tool(app)
async def try_clip_mute(
    session: str, track: int, clip: int, bar: int, bars: int, intent: str
) -> dict:
    """Audition muting one entire Arrangement audio or MIDI clip on a copy. Compare A/B then call decision."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish the previous decision first")
        return await audition(b, track, clip, None, bar, bars, intent)


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    time: float = Field(ge=0)
    value: float = Field(ge=-1, le=1)


@efficient.audition_tool(app)
async def try_automation(
    session: str,
    track: int,
    name: str,
    points: list[Point],
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Record editable Arrangement automation on a fresh Utility effect. Balance (-1 left, +1 right) or Output (-1 to 0 raw attenuation). Pass time/value points in quarter notes relative to the audition, first and last at zero value at both boundaries. Leave tracks disarmed. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="automation",
        track=track,
        name=name,
        points=[p.model_dump() for p in points],
    )


@efficient.audition_tool(app)
async def try_velocity_ramp(
    session: str,
    track: int,
    clip: int,
    note_ids: list[int],
    first: int,
    last: int,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Audition a time-linear velocity ramp between selected note onsets. Use clip_notes IDs. Simultaneous notes receive the same velocity."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish previous audition")
        changes = note_edits.ramp(b.notes(track, clip), note_ids, first, last)
        return await edits.audition_edit(
            b,
            dict(kind="notes", track=track, clip=clip, changes=changes),
            bar,
            bars,
            intent,
        )


@efficient.audition_tool(app)
async def try_edit_notes(
    session: str,
    track: int,
    clip: int,
    changes: list[NotePatch],
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Modify existing Arrangement notes by note_id from clip_notes. Supports velocity, release_velocity, signed velocity_deviation and probability. Times in quarter notes from clip start. Use a single-pass clip and cover both old and new notes. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="notes",
        track=track,
        clip=clip,
        changes=[p.model_dump(exclude_none=True) for p in changes],
    )


@app.tool()
async def sampler_info(
    track: int, device: int = 0, pad: int | None = None, device_id: int | None = None
) -> dict:
    """Inspect a Simpler or list nested targets in an Instrument or Drum Rack. Filter by drum pad note. Select a layer by returned device_id for settings and slice frames."""
    async with lock:
        return samplers.describe(live(), track, device, pad, device_id)


@efficient.audition_tool(app)
async def try_simpler(
    session: str,
    name: str,
    voice: samplers.Voice,
    notes: Notes,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Add editable Simpler and MIDI on a new track. Absolute local path, optional in/out seconds, gain (0.4 unity), semitones and cents. Classic, one_shot or slicing from MIDI 36 with either regions (2–64) or manual slice_frames including the start marker. Notes relative in quarter notes. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="instrument",
        instrument="Simpler",
        name=name,
        voices=[voice.model_dump(exclude_none=True)],
        notes=notes,
    )


@efficient.audition_tool(app)
async def try_drum_rack(
    session: str,
    name: str,
    pads: list[samplers.Pad],
    notes: Notes,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Create a Drum Rack with 1–16 named voices and MIDI. Repeat a note with distinct layer names, nested=true for an Instrument Rack inside the pad. Give note, absolute path, optional trim, gain, pitch, mode and choke. Times in quarter notes. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="instrument",
        instrument="Drum Rack",
        name=name,
        voices=[v.model_dump(exclude_none=True) for v in pads],
        notes=notes,
    )


@efficient.audition_tool(app)
async def try_sampler_edit(
    session: str,
    track: int,
    device: int,
    device_id: int,
    patch: samplers.Change,
    bar: int,
    bars: int,
    intent: str,
    pad: int | None = None,
) -> dict:
    """Use top-level device index and sampler_info leaf device_id, optionally filter by pad. Replace simple audio or edit trim, gain, pitch, mode or chain choke. For slicing pass only expected_slices and slice_frames as full frame lists, preserving first cut. Add/remove in Manual only. Affects all clips. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="sampler",
        track=track,
        device=device,
        device_id=device_id,
        pad=pad,
        patch=patch.model_dump(exclude_none=True),
    )


@app.tool()
async def sample_info(path: str) -> dict:
    """Check an absolute local WAV, AIFF or FLAC path, duration, frames and channels before sequencing."""
    return audio_clips.source(path)


@app.tool(structured_output=False)
async def hear_sample(path: str, offset: float = 0) -> list[AudioContent | TextContent]:
    """Hear up to four seconds of a local sample from offset seconds. Judge edits in the mix with hear."""
    audio_clips.source(path)
    return delivery([preview(path, offset)])[0]


@app.tool()
async def audio_clip(track: int, clip: int = 0) -> dict:
    """Inspect an Arrangement audio clip before editing. Use clip.$id. Markers in beats when warped, seconds otherwise."""
    async with lock:
        info = audio_clips.inspect(live(), track, clip)
        c = info["clip"]
        return dict(
            clip=c,
            mode=next(
                (k for k, v in audio_clips.MODES.items() if v == c["warp_mode"]), None
            )
            if c["warping"]
            else "off",
            marker_count=len(info["markers"]),
            markers=info["markers"][:8],
        )


@efficient.audition_tool(app)
async def try_audio_sequence(
    session: str,
    name: str,
    regions: list[audio_clips.Region],
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Add 1–32 nonoverlapping editable audio clips on a new track. Absolute local path. at is quarter notes from audition start. in_seconds/out_seconds trim the source. Warp omitted plays at tape speed including pitch changes. With warp, beats fits the trimmed region to that duration. Gain 0.4 is unity. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="audio",
        name=name,
        regions=[r.model_dump() for r in regions],
    )


@efficient.audition_tool(app)
async def try_audio_edit(
    session: str,
    track: int,
    clip: int,
    clip_id: int,
    patch: audio_clips.Patch,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Use audio_clip first. Edit gain, or change pitch and mode on a warped clip. trim_start/trim_end remove quarter notes from nonlooping warped audio, keeping its timeline start. Use absolute pitch, include the entire clip. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="audio_edit",
        track=track,
        clip=clip,
        clip_id=clip_id,
        patch=patch.model_dump(),
    )


async def new_edit(session, bar, bars, intent, **spec):
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish the previous decision first")
        if "notes" in spec:
            spec["notes"] = [n.model_dump() for n in spec["notes"]]
        return await edits.audition_edit(b, spec, bar, bars, intent)


@efficient.audition_tool(app)
async def try_instrument(
    session: str,
    instrument: str,
    name: str,
    notes: Notes,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Append a MIDI track, stock instrument and named Arrangement clip. Use Operator, Drift, Analog, Electric, Meld, Wavetable, Tension or Collision. Times in quarter notes from clip start. Hear both mixes then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="instrument",
        instrument=instrument,
        name=name,
        notes=notes,
    )


@efficient.audition_tool(app)
async def try_midi(
    session: str,
    track: int,
    name: str,
    notes: Notes,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """Compose an editable Arrangement clip in empty bars of a MIDI track with sound. Track zero-based, bars one-based, times in quarter notes from clip start. Hear A/B then decide."""
    return await new_edit(
        session, bar, bars, intent, kind="midi", track=track, name=name, notes=notes
    )


@efficient.audition_tool(app)
async def try_effect(
    session: str, track: int, effect: str, bar: int, bars: int, intent: str
) -> dict:
    """Append a stock audio effect such as Reverb, Echo, Delay, Auto Filter or Chorus-Ensemble. Hear A/B then decide."""
    return await new_edit(
        session, bar, bars, intent, kind="effect", track=track, effect=effect
    )


@app.tool()
async def preset_search(
    query: str, source: str = "live", limit: int = 12, tag: str | None = None
) -> dict:
    """Search Live Sounds (.adg/.adv) or source=serum for Serum 2 paths with optional exact tag. Use query="" for tag only. Pass exact name, key and source to try_preset."""
    async with lock:
        return dict(
            source=source,
            presets=await presets.search(live(), source, query, limit, tag),
        )


@app.tool()
async def serum_import(
    session: str,
    path: str,
    name: str,
    mode: serum_io.Mode,
    oscillator: Literal["a", "b", "c"] = "a",
    in_seconds: float = 0.0,
    out_seconds: float | None = None,
    method: serum_io.Method = "harmonics",
    cycles: int = 64,
    root_note: int = 60,
    additional_zones: dict[str, int] | None = None,
) -> dict:
    """Copy local WAV/FLAC/AIFF/MP3/OGG region to Serum. Use returned modules in serum_design. Wavetable only: harmonics needs MIDI root_note, cycles slices equal periods."""
    async with lock:
        b = bind(live(), session)
        require(
            not pending(b) and serum.version() == "2.0.23",
            "Finish pending audition and use Serum 2.0.23",
        )
        return serum_io.ingest(
            b,
            path,
            name,
            mode,
            oscillator,
            in_seconds,
            out_seconds,
            method,
            cycles,
            root_note,
            additional_zones,
        )


@app.tool()
async def serum_samples(query: str = "", limit: int = 12) -> dict:
    """List local Serum keys for sample, granular and spectral engines."""
    return dict(samples=serum_modules.assets.search(query, limit))


@app.tool()
async def serum_synthesize(
    session: str,
    name: str,
    frames: list[serum_modules.assets.Spectrum],
    cycles: int = 64,
) -> dict:
    """Create a local Tables/AMLL wavetable. Supply spectra of 1–64 signed harmonic amplitudes and optional phases in turns. Use its key in modules.tables."""
    async with lock:
        b = bind(live(), session)
        require(
            not pending(b) and serum.version() == "2.0.23",
            "Finish pending audition and use Serum 2.0.23",
        )
        return serum_modules.assets.synthesize(b, name, frames, cycles)


@app.tool()
async def serum_tables(query: str = "", limit: int = 12) -> dict:
    """Find supported Serum wavetable WAVs by path substring. Use exact keys in serum_design modules.tables."""
    return dict(tables=serum_modules.search(query, limit))


@app.tool()
async def serum_profile(
    session: str,
    key: str | None = None,
    saved_track: int | None = None,
    modules: bool = False,
) -> dict:
    """Read Serum 2 controls, units, SHA and session listening history for Init or a preset key. saved_track reads a clean Set's stored controls or checks them against key."""
    async with lock:
        return serum.profile(bind(live(), session), key, saved_track, modules)


@app.tool()
async def serum_design(
    session: str,
    name: str,
    intent: str,
    changes: dict[str, float] | None = None,
    key: str | None = None,
    base_sha256: str | None = None,
    modules: serum_modules.Modules | None = None,
) -> dict:
    """Create a Serum patch from Init or key + base_sha256. See serum_profile(modules=true) for matrix, LFO points, tables and serial FX. Audition with try_preset."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish previous audition")
        return serum.design(b, name, intent, changes or {}, key, base_sha256, modules)


@efficient.audition_tool(app)
async def try_preset(
    session: str,
    source: str,
    name: str,
    key: str,
    notes: Notes,
    bar: int,
    bars: int,
    intent: str,
    clip_name: str = "Answer",
    editor: bool = False,
    compare_key: str | None = None,
) -> dict:
    """New MIDI track. Serum compare_key plays A on identical MIDI before B. Keep adds B only, refine/revert removes both. For unsupported library patches use editor=true then complete_preset."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b) and notes, "Finish previous audition and supply notes")
        spec = dict(
            kind="instrument",
            name=clip_name,
            notes=[n.model_dump() for n in notes],
            configure=False,
        )
        require(
            compare_key is None
            or (source == "serum" and not editor and compare_key != key),
            "Compare two distinct Serum rack keys",
        )
        if source == "live":
            entry, _ = await presets.exact(b, name, key)
            spec.update(instrument=name, preset=entry)
        else:
            require(source == "serum", "Choose live or serum")
            entry = presets.serum_info(key, b.expected.parent)
            require(entry["name"] == name, "Check Serum preset name")
            if key.startswith(presets.PROJECT) or compare_key is not None:
                require(not editor, "Use rack mode for project patches")
                spec["serum_build"] = serum.version()
                serum_modules.verify_tables(b, entry)
            if compare_key is not None:
                spec["reference"] = presets.serum_info(compare_key, b.expected.parent)
                serum_modules.verify_tables(b, spec["reference"])
                require(
                    spec["reference"]["sha256"] != entry["sha256"], "Identical patches"
                )
            if editor:
                info, _ = await plugins.exact(b, "Serum 2", presets.SERUM)
                spec.update(
                    instrument="Serum 2", plugin=info, preset=entry, configure=True
                )
            else:
                spec.update(instrument=name, preset=entry)
        return await edits.audition_edit(b, spec, bar, bars, intent)


@efficient.audition_tool(app, cache=False)
async def complete_preset(session: str, ticket: str, displayed_name: str) -> dict:
    """After visually confirming the new Serum instance's preset title, attest it here and capture B. Hear both takes before decision."""
    async with lock:
        return await edits.complete(
            bind(live(), session), ticket, displayed_name, preset=True
        )


@app.tool()
async def plugin_search(query: str) -> dict:
    """Search installed VSTs by name. Return verified vendor, format, role and exact Live URI for try_plugin."""
    async with lock:
        return dict(plugins=[info for info, _ in await plugins.search(live(), query)])


@efficient.audition_tool(app)
async def try_plugin(
    session: str,
    name: str,
    uri: str,
    bar: int,
    bars: int,
    intent: str,
    track: int | None = None,
    notes: Notes | None = None,
    clip_name: str = "Answer",
    configure: bool = False,
) -> dict:
    """Use exact plugin_search name and URI. Supply track for effects or notes for an instrument on a fresh track. configure=True pauses after insertion for a hidden control. Otherwise hear A/B and decide."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish previous audition")
        info, _ = await plugins.exact(b, name, uri)
        if info["kind"] == "instrument":
            require(
                track is None and notes,
                "Supply notes only. Instruments always use a new track.",
            )
            spec = dict(
                kind="instrument",
                instrument=name,
                name=clip_name,
                notes=[n.model_dump() for n in notes],
            )
        else:
            require(
                track is not None and notes is None,
                "Supply an effect destination track only",
            )
            spec = dict(kind="effect", track=track, effect=name)
        return await edits.audition_edit(
            b, dict(spec, plugin=info, configure=configure), bar, bars, intent
        )


@efficient.audition_tool(app, cache=False)
async def complete_plugin(session: str, ticket: str, expected: str) -> dict:
    """After exiting Configure, verify a newly exposed control by its exact device_parameters name and capture B. Hear both mixes before decision."""
    async with lock:
        return await edits.complete(bind(live(), session), ticket, expected)


@app.tool()
async def favorite_devices(color: int = 1) -> dict:
    """Read Live's local collection (1 red through 7 gray) and matching top-level track devices. Name matches are hints only."""
    async with lock:
        return favorites.discover(live(), color)


@app.tool()
async def device_parameters(
    track: int,
    device: int,
    query: str = "",
    offset: int = 0,
    limit: int = 32,
    detail: bool = False,
    since: str | None = None,
    brief: bool = False,
) -> dict:
    """Filter with query. brief=true for compact rows. since=revision returns changes or a full page on reset. detail=true for all. Use raw values for try_parameter."""
    async with lock:
        b = live()
        info = edits.parameters(b, track, device)
        for p in info["parameters"]:
            p["can_try"] = bool(
                p["is_enabled"] and p["automation_state"] == 0 and p["max"] > p["min"]
            )
        if info["device"]["class_name"] == "PluginDevice":
            info["hint"] = (
                "Missing control? Use Live Configure on the copy, move the plug-in control, exit Configure and save. Or expose it on a Rack Macro."
            )
        if detail:
            return info
        rows = [
            p for p in info["parameters"] if query.casefold() in p["name"].casefold()
        ]
        page = efficient.page(
            b,
            ("params", track, device, info["device"]["$id"], query.casefold()),
            rows,
            (
                "index name value $display can_try"
                if brief
                else "index name value min max $display automation_state can_try is_quantized"
            ).split(),
            offset,
            limit,
            since,
        )
        if not page["delta"]:
            page["hint"] = info.get("hint")
        return dict(device=info["device"]["name"], **page)


@app.tool()
async def parameter_scale(
    track: int,
    device: int,
    parameter: int,
    name: str,
    fractions: list[float] | None = None,
) -> dict:
    """Read Live's display strings at up to 16 positions (0 to 1) without moving a knob. For try_parameter only. Automation has separate saved units."""
    async with lock:
        b = live()
        p = edits.at(edits.parameters(b, track, device)["parameters"], parameter)
        require(p["name"] == name and p["max"] > p["min"], "Check name and range")
        if fractions is None:
            fractions = [0, 0.25, 0.5, 0.75, 1]
        require(
            1 <= len(fractions) <= 16 and all(0 <= f <= 1 for f in fractions),
            "Supply 1 to 16 fractions in [0,1]",
        )
        scale = []
        for f in fractions:
            val = p["min"] + (p["max"] - p["min"]) * f
            if p["is_quantized"]:
                val = round(val)
            display = b.client.send_command(
                "lom_call", dict(path=edits.ref(p), method="str_for_value", args=[val])
            )["result"]
            scale.append(dict(fraction=f, value=val, display=display))
        return dict(parameter=p, scale=scale)


@efficient.audition_tool(app)
async def try_parameter(
    session: str,
    track: int,
    device: int,
    parameter: int,
    name: str,
    value: float,
    bar: int,
    bars: int,
    intent: str,
) -> dict:
    """One enabled, unautomated parameter. Use zero-based indices, exact name and raw value from device_parameters. Hear A/B then decide."""
    return await new_edit(
        session,
        bar,
        bars,
        intent,
        kind="parameter",
        track=track,
        device=device,
        parameter=parameter,
        name=name,
        value=value,
    )


class Breakpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    time: float = Field(ge=0)
    value: float


async def switch_stage(b, session, tx, *, forward):
    base, version = Path(tx["base"]), Path(tx["version"])
    source, dest = (base, version) if forward else (version, base)
    ticket = tx["ticket"]
    version_sha = versions.candidate_sha(b.folder, ticket, tx)
    require(
        pending(b) == [ticket]
        and b.expected == source
        and version == versions.candidate(base.parent, ticket)
        and checksum(base) == tx["base_sha"]
        and checksum(version) == version_sha,
        "Wrong checkpoint or conflicting audition",
    )
    clean_window(source)
    require(bind(b, session).expected == source, "Active Set changed")
    return await open_copy(
        uuid.UUID(session).hex, dest, version_sha if forward else tx["base_sha"]
    )


async def open_stage(b, session, result, automatic, compare):
    if not automatic:
        return result
    token = result["ticket"]
    tx = versions.load(versions.file(b, token, "stage"))
    loaded = await switch_stage(b, session, tx, forward=True)
    return dict(
        ticket=token,
        opened=bool(loaded),
        version=tx["version"],
        baseline=tx["base"],
        a=efficient.take_summary(tx["a"]),
        next_step=f"Call {compare} with this ticket."
        if loaded
        else f"Wait for Live. Verify the version with remix_status before {compare}.",
    )


async def finish_stage(b, session, ticket, choice, heard, confidence):
    tx = versions.load(versions.file(b, ticket, "stage"))
    if tx.get("automatic"):
        require(pending(b) == [tx["ticket"]], "Check pending tickets first")
        clean_window(b.expected)
    result = versions.finish(b, ticket, choice, heard, confidence)
    if not result["complete"]:
        if tx.get("automatic"):
            active = await switch_stage(b, session, tx, forward=False)
            if not active:
                return dict(
                    result,
                    next_step="Wait for Live to load the baseline, then retry the decision.",
                )
            b = active
            result = versions.finish(b, ticket, choice, heard, confidence)
    return release(b, ticket, choice, result)


@app.tool()
async def expression_targets(session: str, track: int, clip: int) -> dict:
    """Read saved MIDI clip, occupied MPE lanes and hash. Save the verified copy first."""
    async with lock:
        b = bind(live(), session)
        sha = versions.sha(b.expected)
        tree = versions.env.read(b.expected)[1]
        meta = expression.check(b, tree, dict(track=track, clip=clip))
        meta["curves"] = expression.curves(tree, track, clip)
        require(sha == versions.sha(b.expected), "Saved Set changed")
        return dict(**meta, set_sha=sha)


@app.tool()
async def stage_expression(
    session: str,
    track: int,
    clip: int,
    dimension: str,
    points: list[Breakpoint],
    bar: int,
    bars: int,
    intent: str,
    set_sha: str,
    note_id: int | None = None,
    automatic: bool = True,
) -> dict:
    """New lane in a sibling Set. bend is clip-relative in beats, values -1..1. For MPE use note_id and note-relative beats from zero. pitch is semitones at ±48 range, pressure and slide are 0..1. Center pitch at both ends. Auto-save and open by default, then call compare_expression. Switching clears Undo."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish prior decision")
        result = await versions.stage(
            b,
            dict(
                kind="expression",
                track=track,
                clip=clip,
                dimension=dimension,
                note_id=note_id,
                points=[p.model_dump() for p in points],
            ),
            bar,
            bars,
            intent,
            set_sha,
            automatic=automatic,
        )
        return await open_stage(b, session, result, automatic, "compare_expression")


@efficient.audition_tool(app, cache=False)
async def compare_expression(session: str, ticket: str) -> dict:
    """Verify saved MIDI, capture B and compare with A. Listen to both before decision."""
    async with lock:
        return await versions.audition(bind(live(), session), ticket, midi=True)


@app.tool()
async def automation_targets(session: str, track: int, device: int) -> dict:
    """Read stock, Rack Macro and configured VST float targets, saved units, blocked reasons, absolute beats and Set hash. Save the copy first."""
    async with lock:
        return versions.targets(bind(live(), session), track, device)


@app.tool()
async def stage_device_automation(
    session: str,
    track: int,
    device: int,
    parameter: int,
    name: str,
    points: list[Breakpoint],
    bar: int,
    bars: int,
    intent: str,
    set_sha: str,
    automatic: bool = True,
) -> dict:
    """Capture A and write a new sibling Set. Use automation_targets units, time in quarter notes from audition start. Match both edges. Auto-save and open by default, then call compare_device_automation. Switching clears Undo."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish previous decision first")
        spec = dict(
            kind="device_automation",
            track=track,
            device=device,
            parameter=parameter,
            name=name,
            points=[p.model_dump() for p in points],
        )
        result = await versions.stage(
            b, spec, bar, bars, intent, set_sha, automatic=automatic
        )
        return await open_stage(
            b, session, result, automatic, "compare_device_automation"
        )


@efficient.audition_tool(app, cache=False)
async def compare_device_automation(session: str, ticket: str) -> dict:
    """Capture B in the staged Set. Hear both before decision. Automatic mode saves B and reopens A on rejection."""
    async with lock:
        return await versions.audition(bind(live(), session), ticket)


@app.tool()
async def device_automation_timing(session: str, ticket: str) -> dict:
    """Read saved envelope point errors in milliseconds. Call after keeping and saving the version in Live."""
    async with lock:
        b = bind(live(), session)
        return versions.timing(b, versions.load(versions.file(b, ticket, "stage")))


def pending(b):
    return sorted(
        {
            p.name.split("-")[0]
            for suffix in ("pair", "stage", "configure")
            for p in b.folder.glob("*-" + suffix + ".json")
            if not p.with_name(p.name.replace("-" + suffix, "-decision")).exists()
        }
    )


def latest_change(b):
    """The newest edit still in place. Restoring it checks the Set as usual."""
    waiting = pending(b)
    if waiting:
        require(len(waiting) == 1, f"Several pending tickets. Choose one: {waiting}")
        return waiting[0]

    def reversed_already(token):
        if (b.folder / (token + "-rollback.json")).exists():
            return True
        decided = b.folder / (token + "-decision.json")
        return decided.exists() and json.loads(decided.read_text(encoding="utf8"))[
            "decision"
        ] in ("revert", "refine")

    edits_made = [
        p
        for p in b.folder.glob("*.json")
        if len(p.stem) == 32 and set(p.stem) <= set("0123456789abcdef")
    ]
    undone = set()
    for p in sorted(edits_made, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        if p.stem in undone or reversed_already(p.stem):
            continue
        # Undoing a mute is recorded as an edit too, naming the one it undid.
        undoes = json.loads(p.read_text(encoding="utf8")).get("undoes")
        if undoes is None:
            return p.stem
        undone.add(undoes)
    require(False, "No change left to roll back")


def release(b, ticket, choice, result):
    if result.get("complete") is not False and not pending(b):
        result["cleanup"] = retention.rotate(b, ticket=ticket, choice=choice)
    return result


@app.tool()
async def decision(
    session: str, ticket: str, choice: str, heard: str, confidence: str
) -> dict:
    """Finish listening first. Keep B or restore A via refine/revert. Releases superseded recordings."""
    async with lock:
        b = bind(live(), session)
        if versions.file(b, ticket, "stage").exists():
            return await finish_stage(b, session, ticket, choice, heard, confidence)
        require(
            versions.file(b, ticket, "pair").exists(),
            "Finish Configure via complete_plugin or rollback first.",
        )
        return release(b, ticket, choice, decide(b, ticket, choice, heard, confidence))


@app.tool()
async def rollback(session: str, ticket: str | None = None) -> dict:
    """Revert a pending audition or a verified prior edit in the same open Set. Omit ticket for the latest change. Refuses conflicts."""
    async with lock:
        b = bind(live(), session)
        if ticket is None:
            ticket = latest_change(b)
        if versions.file(b, ticket, "stage").exists():
            return await finish_stage(
                b, session, ticket, "revert", "Earlier version retained.", "unrated"
            )
        if ticket in pending(b):
            if (
                versions.file(b, ticket, "configure").exists()
                and not versions.file(b, ticket, "pair").exists()
            ):
                return await edits.complete(b, ticket, None, abort=True)
            result = decide(
                b,
                ticket,
                "revert",
                "Earlier version retained. No listening judgment.",
                "unrated",
            )
            return release(b, ticket, "revert", result)
        require(not pending(b), "Finish pending audition first")
        token = uuid.UUID(ticket).hex
        require(
            (b.folder / (token + ".json")).is_file(),
            "No completed edit has this ticket. A failed batch reports its own recovery.",
        )
        tx = json.loads((b.folder / (token + ".json")).read_text(encoding="utf8"))
        if "spec" in tx:
            record = b.folder / (token + "-rollback.json")
            require(not record.exists(), "Already restored")
            result = edits.restore(b, tx)
            save(record, result)
        else:
            record = b.folder / (token + "-rollback.json")
            require(not record.exists(), "Already restored")
            result = dict(inverse=b.revert(ticket))
            save(record, result)
        b.mix_cache = b.candidate = None
        return release(b, ticket, "revert", result)


def preview(path, offset):
    info = sf.info(path)
    require(0 <= offset < info.duration and info.channels in (1, 2), "Invalid preview")
    x, sr = sf.read(
        path,
        start=round(offset * info.samplerate),
        frames=4 * info.samplerate,
        always_2d=True,
    )
    if info.channels == 1:
        x = x.repeat(2, axis=1)
    return resampled(x, sr)


def delivery(blocks):
    encoded, levels = encode_previews(blocks)
    audio = [
        AudioContent(data=base64.b64encode(data).decode(), mime_type="audio/wav")
        for data in encoded
    ]
    if levels["preview_gain_db"]:
        audio.append(TextContent(text=json.dumps(levels)))
    return audio, levels


@app.tool(structured_output=False)
async def hear(
    session: str,
    take: str | None = None,
    offset: float = 0,
    file: str = "range.wav",
    blocks: int = 1,
    ticket: str | None = None,
) -> list[AudioContent | TextContent]:
    """Native audio from offset seconds. Supply take for 1–4 four-second blocks, or ticket for raw A then B (1–2 blocks each). Confirm delivery."""
    async with lock:
        require(
            file in ("range.wav", "matched-A.wav", "matched-B.wav", "with-tail.wav"),
            "Unknown copy",
        )
        require((take is None) != (ticket is None), "Give either take or ticket")
        root = RUNS / uuid.UUID(session).hex / "evidence"
        if ticket is not None:
            require(
                file == "range.wav" and 1 <= blocks <= 2,
                "For pairs use raw audio, 1–2 blocks per take",
            )
            token = uuid.UUID(ticket).hex
            record = root / f"{token}-pair.json"
            require(record.resolve() == record and record.is_file(), "Unknown pair")
            pair = json.loads(record.read_text(encoding="utf8"))
            require(pair["ticket"] == token, "Wrong pair")
            takes = [Path(pair[k]["directory"]).parent.name for k in ("a", "b")]
        else:
            require(1 <= blocks <= 4, "Request 1–4 blocks")
            takes = [take]
        audio = []
        delivered = []
        for item in takes:
            folder = root / uuid.UUID(item).hex / "audio"
            path = folder / file
            require(
                path.resolve() == path and (folder / "quality.json").is_file(),
                "Invalid take",
            )
            require(
                path.is_file(),
                "Audio released or missing. Listen again for a fresh take.",
            )
            duration = sf.info(path).duration
            require(
                0 <= offset < duration,
                f"This take plays {duration:.2f} s. Choose an offset from 0 to below that",
            )
            if delivered:
                require(duration == delivered[0][1], "Different take durations")
            audio.extend(
                preview(path, offset + 4 * i)
                for i in range(blocks)
                if offset + 4 * i < duration
            )
            delivered.append((folder, duration))
        audio, levels = delivery(audio)
        for folder, duration in delivered:
            save(
                folder / f"delivery-{time.time_ns()}.json",
                dict(
                    file=file,
                    **levels,
                    offset=offset,
                    seconds=min(duration - offset, blocks * 4),
                    sent=time.time(),
                ),
            )
        return audio


@app.tool()
async def measure(
    session: str,
    take: str | None = None,
    ticket: str | None = None,
    reference: str | None = None,
) -> dict:
    """Loudness, true peak, dynamics, band balance and stereo of a recorded take, or of A and the change to B for a ticket. No playback. reference is an absolute local WAV/AIFF/FLAC to compare a take with, including EQ Eight suggestions. Numbers support listening, they do not replace it."""
    require((take is None) != (ticket is None), "Give either take or ticket")
    require(ticket is None or reference is None, "Compare a single take to a reference")
    async with lock:
        root = RUNS / uuid.UUID(session).hex / "evidence"
        if ticket is not None:
            a, after = [
                await asyncio.to_thread(measuring.describe, p)
                for p in measuring.pair(root, ticket)
            ]
            return dict(
                a=a,
                b_minus_a=measuring.difference(a, after),
                b_observations=after["observations"],
            )
        path = measuring.folder(root, take)
        result = await asyncio.to_thread(measuring.describe, path)
        if reference is not None:
            result["reference"] = await asyncio.to_thread(
                measuring.against, path, reference
            )
        return result


@app.tool()
async def mix_report(
    session: str, bar: int, bars: int = 8, compare_bar: int | None = None
) -> dict:
    """Level, fader, pan, width, solo and routing state of every sounding track, group and return, as heard after group effects. bands: who leads each range. compete: pairs within 6 dB in a range, with % of the rarer one's time. covered_pct: share 10 dB or more under the rest, normal for a background layer. not_heard: why others are silent. Plays 1-16 bars one to three times. compare_bar adds level changes in a second section. Use it to choose what to listen to, then judge by ear."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish pending audition first")
        require(1 <= bars <= 16 and bar >= 1, "Report 1-16 bars")
        return await mixing.run(b, bar, bars, compare_bar)


@app.tool(structured_output=False)
async def listen_preview(
    session: str,
    bar: int,
    bars: int,
    pre: float = 1,
    tail: float = 0,
    offset: float = 0,
    blocks: int = 1,
    solo: list[composition.Index] | None = None,
) -> list[TextContent | AudioContent]:
    """Capture once with measurements and up to four 4-second audio blocks. Optional solo=[track indices] isolates 1–16 tracks through Main and restores solo flags. Start with no solos. Use hear for remaining offsets."""
    require(1 <= blocks <= 4 and offset >= 0, "Invalid preview request")
    if solo is None:
        take = await listen(session, bar, bars, pre, tail)
    else:
        async with lock:
            b = bind(live(), session)
            require(not pending(b), "Finish pending audition before soloing")
            take = await track_ops.solo_capture(b, solo, bar, bars, pre, tail)
            take = dict(take, cleanup=retention.rotate(b, context=take))
    summary = efficient.take_summary(take)
    if solo is not None:
        summary.update(solo=solo, restored=True)
    try:
        audio = await hear(
            session,
            take=summary["take"],
            offset=offset,
            blocks=blocks,
            file="with-tail.wav" if summary.get("tail_s") else "range.wav",
        )
    except Exception as exc:
        summary.update(
            audio_error=str(exc),
            retry="Use hear with this take. Measurements only until audio arrives.",
        )
        audio = []
    return [TextContent(text=json.dumps(summary)), *audio]


@app.tool(structured_output=False)
async def compare_sounds(
    session: str,
    track: composition.Target | None = None,
    bar: int = 1,
    bars: int = 2,
    options: list[sounds.Option] | None = None,
    ticket: str | None = None,
    keep: Literal["A", "B", "C", "D"] | None = None,
) -> list[TextContent | AudioContent]:
    """Hear a MIDI track's part (1-4 bars) on its own sound (A) and up to three others (B-D), in the mix at matched loudness. The effects, group and sends stay. Options: stock instrument name with controls, or name and key from preset_search with source live or serum. Restores the Set. Then ticket and keep put one in place and retire the old track. Rollback undoes it."""
    async with lock:
        b = bind(live(), session)
        require(not pending(b), "Finish pending audition first")
        if ticket is not None:
            require(keep and not options, "Give ticket and keep alone")
            result = await sounds.choose(b, ticket, keep)
            return [TextContent(text=json.dumps(result))]
        require(
            track is not None and options and len(options) <= 3 and keep is None,
            "Give a track and 1-3 options",
        )
        require(1 <= bars <= 4 and bar >= 1, "Compare 1-4 bars")
        result, blocks = await sounds.compare(b, track, bar, bars, options, preview)
        audio, _ = delivery(blocks)
        return [TextContent(text=json.dumps(result)), *audio]


async def main(a):
    if a.action == "doctor":
        close()
        return doctor.run("127.0.0.1", connection.live_port())
    if a.action == "prepare":
        return reserve()
    if a.action == "remix":
        return await prepare_remix()
    if a.action == "inspect":
        return await inspect_set(True)
    if a.action == "study":
        return await study(a.session)
    b = bind(live(), a.session)
    if a.action == "calibrate":
        return await checks.cut(b)
    if a.action == "blind":
        dest = b.folder / ("blind" + str(a.round))
        await checks.trial(b, dest, a.round)
        return dict(pair=str(dest))
    if a.action == "pending":
        return dict(tickets=pending(b))
    if a.action == "capture":
        return await listen(a.session, a.bar, a.bars, a.pre, a.tail)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=PROGRAM)
    p.add_argument(
        "action",
        choices="serve prepare remix doctor inspect study calibrate blind pending capture".split(),
    )
    p.add_argument("session", nargs="?")
    p.add_argument("--bar", type=int, default=1)
    p.add_argument("--bars", type=int, default=2)
    p.add_argument("--pre", type=float, default=1)
    p.add_argument("--tail", type=float, default=0)
    p.add_argument("--round", type=int, choices=[1, 2], default=1)
    args = p.parse_args()
    if args.action == "serve":
        app.run()
    else:
        try:
            result = asyncio.run(main(args))
            print(json.dumps(result, indent=2))
            if args.action == "doctor" and not result["ok"]:
                sys.exit(1)
        finally:
            close()
