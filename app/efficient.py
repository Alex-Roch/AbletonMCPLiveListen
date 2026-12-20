"""Compact MCP projections and short-lived, connection-scoped mix evidence."""

from contextvars import ContextVar
import functools
import inspect
import hashlib
import json
import time
from pathlib import Path
from mcp.server.mcpserver import MCPServer
from listening import require
from bridge import check_copy

reuse_enabled = ContextVar("reuse_enabled", default=False)
TTL = 120


def input_schema(value):
    """Drop generated display titles without touching field names or validation."""
    if isinstance(value, list):
        return [input_schema(v) for v in value]
    if not isinstance(value, dict):
        return value
    return {
        k: {name: input_schema(v) for name, v in child.items()}
        if k in ("properties", "$defs")
        else input_schema(child)
        for k, child in value.items()
        if k != "title"
    }


class CompactServer(MCPServer):
    """Trim the public companion's discovery and text, leaving the Live client alone."""

    async def list_tools(self):
        tools = await super().list_tools()
        return [
            t.model_copy(update={"input_schema": input_schema(t.input_schema)})
            for t in tools
        ]

    async def call_tool(self, name, arguments, context=None):
        result = await super().call_tool(name, arguments, context)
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
        state,
    )


def evidence(take):
    folder = Path(take["directory"])
    hashes = []
    for name in ("range.wav", "quality.json"):
        p = folder / name
        require(p.resolve() == p, "Linked evidence")
        with p.open("rb") as f:
            hashes.append(hashlib.file_digest(f, "sha256").digest())
    return hashes


def entry(key, take):
    if key is None:
        return None
    return (key, time.monotonic(), take, evidence(take))


async def baseline(b, bar, bars, pre, tail, state=None):
    cached = getattr(b, "mix_cache", None)
    b.mix_cache = b.candidate = None
    if not reuse_enabled.get():
        return await b.capture(bar, bars, pre, tail)
    state = state or b.fingerprint()
    key = identity(b, bar, bars, pre, tail, state)
    if key and cached and cached[0] == key and 0 <= time.monotonic() - cached[1] < TTL:
        try:
            if evidence(cached[2]) == cached[3]:
                b.mix_cache = cached
                return dict(cached[2], reused=True)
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
    current = identity(b, *key[5:9], state or b.fingerprint())
    if current and current[:-1] == key[:-1]:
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
    return dict(
        take=Path(take["directory"]).parent.name,
        beats=r["requested_beats"],
        capture_beats=r["capture_beats"],
        capture_s=0 if take.get("reused") else r["capture_seconds"],
        reused=bool(take.get("reused")),
        peak=round(r["requested"]["peak"], 5),
        full_scale=r["requested"]["at_full_scale"],
        rms=r["requested"]["rms_dbfs"],
    )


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


def overview(state):
    s = state["song"]

    def track(t, i):
        clips = t.get("clips", [])
        route = t.get("output_routing_type")
        return dict(
            index=i,
            name=t["name"],
            out=route.get("display_name") if isinstance(route, dict) else route,
            flags=[
                k for k in ("mute", "solo", "arm", "is_foldable") if t.get(k) is True
            ],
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
    return dict(
        columns=columns,
        total=len(rows),
        offset=offset,
        rows=[[r.get(k) for k in columns] for r in rows[offset : offset + limit]],
    )
