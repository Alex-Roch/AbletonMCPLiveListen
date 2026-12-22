"""Compact MCP projections and short-lived, connection-scoped mix evidence."""

from contextvars import ContextVar
import functools
import inspect
import hashlib
import os
from collections import OrderedDict
import json
import time
import uuid
import retention
from pathlib import Path
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from MCP_Server.connection import AbletonConnectionError
from listening import Range, require, subrange
from bridge import check_copy

reuse_enabled = ContextVar("reuse_enabled", default=False)
TTL = 120
CORE = frozenset(
    "prepare_remix save_remix song_map finish_check remove_retired register_copy remix_status inspect_set style project_recap new_destination clip_notes "
    "listen listen_preview hear compose_batch compare_sounds try_mute try_clip_mute try_velocity_ramp try_edit_notes try_instrument "
    "try_midi try_effect measure mix_report device_parameters parameter_scale try_parameter decision rollback".split()
)


def input_schema(value):
    """Drop titles, null branches, closed-object flags and false defaults.

    Field names stay, and an optional switch is off unless given. The server still validates against the full model.
    """
    if isinstance(value, list):
        return [input_schema(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, child in value.items():
        if (
            k == "title"
            or (k == "default" and (child is None or child is False))
            or (k == "additionalProperties" and child is False)
            or k == "discriminator"
        ):
            continue
        if k in ("properties", "$defs"):
            out[k] = {name: input_schema(v) for name, v in child.items()}
        elif k in ("anyOf", "oneOf"):
            rest = [input_schema(v) for v in child if v != {"type": "null"}]
            if len(rest) == 1:
                out.update(rest[0])
            else:
                out["anyOf"] = rest
        else:
            out[k] = input_schema(child)
    return out


def optional_session(schema):
    """The open verified copy is the default, so callers may leave session out."""
    if "session" in schema.get("properties", {}) and "session" in schema.get(
        "required", []
    ):
        required = [name for name in schema["required"] if name != "session"]
        schema = {k: v for k, v in schema.items() if k != "required"}
        if required:
            schema["required"] = required
    return schema


class CompactServer(MCPServer):
    """Trim the public companion's discovery and text, leaving the Live client alone."""

    open_session = None  # async callable returning the open verified copy's ID

    async def list_tools(self):
        tools = await super().list_tools()
        if os.getenv("AMLL_PROFILE") == "core":
            tools = [tool for tool in tools if tool.name in CORE]
        return [
            t.model_copy(
                update={"input_schema": optional_session(input_schema(t.input_schema))}
            )
            for t in tools
        ]

    async def call_tool(self, name, arguments, context=None):
        if self.open_session and (arguments or {}).get("session") is None:
            tool = self._tool_manager.get_tool(name)
            if tool and "session" in tool.parameters.get("required", []):
                arguments = dict(arguments or {}, session=await self.open_session())
        try:
            result = await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            # The SDK hides unexpected errors. A lost connection is worth naming.
            if not isinstance(exc.__cause__, (OSError, AbletonConnectionError)):
                raise
            raise ToolError(
                f"Error executing tool {name}: Live stopped answering. Wait if it is "
                "starting or busy, then call remix_status. After an edit, check pending "
                "there before repeating it."
            ) from exc
        if not getattr(result, "is_error", False):
            for part in getattr(result, "content", []):
                if part.type == "text" and part.text.startswith(("{\n", "[\n")):
                    try:
                        value = json.loads(part.text)
                    except ValueError:
                        continue
                    part.text = json.dumps(
                        value, ensure_ascii=False, separators=(",", ":")
                    )
        return result


def build(folder):
    """A short name for the code in a folder, to notice an update under a running server."""
    h = hashlib.sha256()
    for path in sorted(Path(folder).glob("*.py")):
        if not path.name.startswith("test_"):
            h.update(path.name.encode() + path.read_bytes().replace(b"\r", b""))
    return h.hexdigest()[:8]


def recap(folder, limit, brief):
    require(1 <= limit <= 20, "Use 1–20 recent decisions")
    if brief is not None:
        require(len(brief) <= 800, "Keep the project brief under 800 characters")
        from listening import save

        save(folder / f"brief-{time.time_ns()}.json", dict(brief=brief))

    def read(p):
        return json.loads(p.read_text(encoding="utf8"))

    latest = max(folder.glob("brief-*.json"), default=None)
    recent = []
    for file in sorted(
        folder.glob("*-decision.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
    ):
        record = read(file)
        pair = record.get("pair")
        if not pair or record.get("confidence") == "unrated":
            continue
        edit = pair.get("edit", {})
        takes = [pair[k] for k in ("a", "b")]
        recent.append(
            dict(
                bar=pair["bar"],
                bars=pair["bars"],
                idea=edit.get("kind", "mute"),
                intent=pair["intent"][:160],
                heard=record.get("heard", "")[:220],
                decision=record["decision"]
                if not file.with_name(
                    file.name.replace("-decision", "-rollback")
                ).exists()
                else "rolled back",
                confidence=record.get("confidence"),
                reused=bool(takes[0].get("reused")),
                capture_s=round(
                    sum(
                        x["report"]["capture_seconds"]
                        for x in takes
                        if not x.get("reused")
                    ),
                    2,
                ),
                after_audio_s=record.get("last_audio_to_decision_s"),
            )
        )
        if len(recent) >= limit:
            break
    return dict(brief=read(latest)["brief"] if latest else "", recent=recent)


def identity(b, bar, bars, pre, tail, state):
    s = b.song()
    check_copy(s, b.expected)
    st = b.expected.stat()
    if s.get("re_enable_automation_enabled") is not False or getattr(
        b, "random_notes", False
    ):
        return None
    # Visible media can change in place while the LOM path stays the same.
    media = {}
    for name in getattr(b, "media_paths", ()):
        if not isinstance(name, str) or not name:
            return None
        if name in media:
            continue
        path = Path(name)
        if not path.is_absolute() or path.drive.startswith("\\\\"):
            return None
        try:
            info = path.stat()
        except OSError:
            return None
        media[name] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return (
        b.folder,
        b.expected,
        s["$id"],
        st.st_mtime_ns,
        st.st_size,
        bar,
        bars,
        pre,
        tail,
        (state, media),
    )


def evidence(take):
    folder = Path(take["directory"])
    hashes = []
    files = ["range.wav", "quality.json"]
    if take.get("report", {}).get("request", {}).get("tail"):
        files.append("with-tail.wav")
    for name in files:
        p = folder / name
        require(p.resolve() == p, "Linked evidence")
        with p.open("rb") as f:
            hashes.append(hashlib.file_digest(f, "sha256").digest())
    return hashes


def entry(key, take):
    if key is None:
        return None
    return (key, time.monotonic(), take, evidence(take))


def from_context(b, cached, key):
    old, created, take, hashes = cached
    if (
        old[:5] != key[:5]
        or old[-1] != key[-1]
        or not 0 <= time.monotonic() - created < TTL
    ):
        return None
    if evidence(take) != hashes:
        return None
    if old == key:
        return dict(take, reused=True)
    report = take.get("report", {})
    if report.get("mode") != "Live":
        return None
    # A and B must start transport at the same beat for effects and instruments.
    source = Range(**report["request"])
    bar, bars, pre, tail = key[5:9]
    span = Range(bar, bars, source.bpm, source.meter, pre, tail)
    if (
        span.first != source.first
        or span.start < source.start
        or span.end + tail > source.end + source.tail
    ):
        return None
    last = getattr(b, "last_excerpt", None)
    if last and last[0] == key and last[1] == created and evidence(last[2]) == last[3]:
        return last[2]
    needed = span.seconds(span.end - span.start + tail) * report["rate"] * 8
    require(
        b.audio_bytes() + needed * (2 if tail else 1) + 4096 <= 512 * 1024**2,
        "Audio budget reached",
    )
    out = b.folder / uuid.uuid4().hex / "audio"
    child = subrange(take, source, span, out)
    retention.record(b, out.parent, child["report"], None)
    b.last_excerpt = (key, created, child, evidence(child))
    return child


async def baseline(b, bar, bars, pre, tail, state=None):
    cached = getattr(b, "mix_cache", None)
    b.mix_cache = b.candidate = None
    if not reuse_enabled.get():
        return await b.capture(bar, bars, pre, tail)
    state = state or b.fingerprint()
    key = identity(b, bar, bars, pre, tail, state)
    if key and cached:
        try:
            hit = from_context(b, cached, key)
            if hit:
                b.mix_cache = cached
                return hit
        except (OSError, RuntimeError):
            pass
    take = await b.capture(bar, bars, pre, tail)
    if key and identity(b, bar, bars, pre, tail, b.fingerprint()) == key:
        b.mix_cache = entry(key, take)
    return take


def offer(b, pair, state=None):
    if not reuse_enabled.get() or not getattr(b, "mix_cache", None):
        return
    key = b.mix_cache[0]
    req = pair["b"]["report"]["request"]
    current = identity(
        b, req["bar"], req["bars"], req["pre"], req["tail"], state or b.fingerprint()
    )
    if current and current[:5] == key[:5]:
        b.candidate = (pair["ticket"], entry(current, pair["b"]))
    else:
        b.mix_cache = None


def decided(b, token, choice):
    candidate = getattr(b, "candidate", None)
    b.candidate = None
    if not candidate or candidate[0] != token:
        b.mix_cache = None
    elif choice == "keep":
        b.mix_cache = candidate[1]


def take_summary(take):
    r = take["report"]
    result = dict(
        take=Path(take["directory"]).parent.name,
        beats=r["requested_beats"],
        capture_beats=r["capture_beats"],
        # What hear can play. capture_s is the time Live spent recording.
        audio_s=round(
            (r["requested_frames"][1] - r["requested_frames"][0]) / r["rate"], 3
        ),
        capture_s=0 if take.get("reused") else r["capture_seconds"],
        reused=bool(take.get("reused")),
        peak=round(r["requested"]["peak"], 5),
        full_scale=r["requested"]["at_full_scale"],
        rms=r["requested"]["rms_dbfs"],
    )
    if tail := r["capture_beats"][1] - r["requested_beats"][1]:
        span = r["requested_beats"][1] - r["requested_beats"][0]
        result["tail_s"] = round(result["audio_s"] * tail / span, 3)
    if any(take.get("cleanup", {}).values()):
        result["cleanup"] = take["cleanup"]
    return result


def compact(result):
    if "report" in result and "directory" in result:
        return take_summary(result)
    if "comparison" not in result or "b" not in result:
        return result
    c = result["comparison"]
    return {
        **{
            k: result[k]
            for k in (
                "ticket",
                "bar",
                "bars",
                "next_step",
                "base",
                "version",
                "audio_track",
                "sampler_track",
            )
            if k in result
        },
        "a": take_summary(result["a"]),
        "b": take_summary(result["b"]),
        "lag_frames": c["lag_frames"],
        "delta_db": round(c["delta_db"], 3),
        "correlation": round(c["correlation"], 4),
    }


def audition_tool(app, cache=True):
    """Keep direct Python callers and disk records full fidelity."""

    def register(fn):
        @functools.wraps(fn)
        async def projected(*args, detail=False, reuse=False, **kwargs):
            ctx = reuse_enabled.set(cache and reuse)
            try:
                result = await fn(*args, **kwargs)
                return result if detail else compact(result)
            finally:
                reuse_enabled.reset(ctx)

        sig = inspect.signature(fn)
        extra = [
            inspect.Parameter(
                name, inspect.Parameter.KEYWORD_ONLY, annotation=bool, default=False
            )
            for name in (("detail", "reuse") if cache else ("detail",))
        ]
        projected.__signature__ = sig.replace(
            parameters=[*sig.parameters.values(), *extra]
        )
        app.tool()(projected)
        return fn

    return register


def overview(state, frozen=()):
    s = state["song"]
    held = {t["$id"] for t in frozen if t.get("is_frozen") is True}

    def track(t, i):
        clips = t.get("clips", [])
        route = t.get("output_routing_type")
        return dict(
            index=i,
            name=t["name"],
            out=route.get("display_name") if isinstance(route, dict) else route,
            flags=[
                k for k in ("mute", "solo", "arm", "is_foldable") if t.get(k) is True
            ]
            + (["is_frozen"] if t["$id"] in held else []),
            devices=[d["name"] for d in t["devices"]],
            clips=len(clips),
            beats=[
                min(c["start_time"] for c in clips),
                max(c["end_time"] for c in clips),
            ]
            if clips
            else [],
        )

    return dict(
        tempo=s["tempo"],
        meter=[s["signature_numerator"], s["signature_denominator"]],
        tracks=[track(t, i) for i, t in enumerate(state["tracks"])],
        returns=[track(t, i) for i, t in enumerate(state["returns"])],
        main=track(state["main"], None),
    )


def table(rows, columns, offset, limit):
    require(
        offset >= 0 and 1 <= limit <= 256, "Use a nonnegative offset and limit 1–256"
    )

    # JSON numeric values stay exact. Avoid repeating .0 for every MIDI
    # velocity, time, switch and parameter bound on a page.
    def cell(value):
        if type(value) is float and value.is_integer() and abs(value) < 2**53:
            return int(value)
        return value

    return dict(
        columns=columns,
        total=len(rows),
        offset=offset,
        rows=[[cell(r.get(k)) for k in columns] for r in rows[offset : offset + limit]],
    )


def page(b, scope, rows, columns, offset, limit, since):
    """Always read Live first. Only the emitted text is incremental."""
    full = table(rows, columns, offset, limit)
    ids = tuple(
        (r.get("$id"), r.get(columns[0])) for r in rows[offset : offset + limit]
    )
    key = (scope, tuple(columns), offset, limit, len(rows), ids)
    pages = getattr(b, "pages", None)
    if pages is None:
        pages = b.pages = OrderedDict()
    prev = pages.get(since)
    if prev and prev[0] == key and prev[1] == full["rows"]:
        pages.move_to_end(since)
        return dict(revision=since, delta=True, rows=[])
    revision = uuid.uuid4().hex[:16]
    pages[revision] = (key, full["rows"])
    while len(pages) > 16:
        pages.popitem(last=False)
    if prev and prev[0] == key:
        changed = [
            row for row, old in zip(full["rows"], prev[1], strict=True) if row != old
        ]
        return dict(revision=revision, delta=True, columns=columns, rows=changed)
    return dict(revision=revision, delta=False, **full)
