"""Read-only profile, or a reversible Study Rim fixture trial. No remote telemetry."""

import argparse
import asyncio
import json
import time
import companion as api
from listening import require


async def run(session, warm=False):
    b = api.live()
    count = 0
    metrics = []
    raw = b.client.send_command

    def counted(*args, **kwargs):
        nonlocal count
        count += 1
        return raw(*args, **kwargs)

    b.client.send_command = counted

    async def measure(name, **args):
        start = time.perf_counter()
        n = count
        reply = await api.app.call_tool(name, args)
        data = reply.content[0].text
        result = json.loads(data)
        row = dict(
            tool=name,
            seconds=round(time.perf_counter() - start, 3),
            calls=count - n,
            text_bytes=len(data.encode()),
        )
        if name == "try_mute":
            pair = json.loads(
                (b.folder / (result["ticket"] + "-pair.json")).read_text(
                    encoding="utf8"
                )
            )
            row.update(
                ticket=result["ticket"],
                music_s=round(
                    sum(
                        (
                            p["report"]["capture_beats"][1]
                            - p["report"]["capture_beats"][0]
                        )
                        * 60
                        / p["report"]["request"]["bpm"]
                        for p in (pair["a"], pair["b"])
                        if not p.get("reused")
                    ),
                    3,
                ),
                capture_s=[
                    p["report"]["capture_seconds"]
                    for p in (pair["a"], pair["b"])
                    if not p.get("reused")
                ],
            )
        metrics.append(row)
        print(json.dumps(row), flush=True)
        return result

    if session is None:
        tools = await api.app.list_tools()
        schemas = [t.model_dump(mode="json", exclude_none=True) for t in tools]
        status = await measure("remix_status", overview=True)
        print(
            json.dumps(
                dict(
                    read_only=True,
                    tracks=len(status["overview"]["tracks"]),
                    tools=len(tools),
                    schema_bytes=len(
                        json.dumps(
                            schemas, ensure_ascii=False, separators=(",", ":")
                        ).encode()
                    ),
                    instruction_bytes=len(api.app.instructions.encode()),
                )
            )
        )
        return

    status = await measure("remix_status")
    require(
        status.get("session") == session
        and not status["pending"]
        and not status["protected"],
        "Use the idle verified test copy",
    )
    await measure("inspect_set")
    await measure("device_parameters", track=8, device=0)
    await measure("clip_notes", track=5)
    target = b.notes(5, 0)
    require(
        target["track"]["name"] == "Study Rim"
        and b.notes(8, 0)["track"]["name"] == "Study Glass",
        "Use the test fixture only",
    )
    stamp = b.fingerprint()
    base = None
    for _ in range(2):
        args = dict(
            session=session,
            track=5,
            clip=0,
            note_id=target["notes"][1]["note_id"],
            bar=1,
            bars=2,
            intent="Benchmark beat four dropout. Always restore.",
        )
        if warm:
            args["reuse"] = True
        pair = await measure("try_mute", **args)
        await measure("rollback", session=session, ticket=pair["ticket"])
        require(b.fingerprint() == stamp and b.notes(5, 0) == target, "Fixture changed")
        if warm:
            if base is not None:
                require(
                    pair["a"]["reused"] and pair["a"]["take"] == base,
                    "Baseline was not reused",
                )
            base = pair["a"]["take"]
    print(
        json.dumps(
            dict(
                restored=True,
                totals={
                    k: round(sum(row[k] for row in metrics), 3)
                    for k in ("seconds", "calls", "text_bytes")
                },
                captures=sum(len(row.get("capture_s", [])) for row in metrics),
                playback_s=round(sum(row.get("music_s", 0) for row in metrics), 3),
                overhead_s=round(
                    sum(row["seconds"] - row.get("music_s", 0) for row in metrics), 3
                ),
                undo=b.get(
                    "live_set", "can_undo can_redo re_enable_automation_enabled"
                ),
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--test-copy")
    mode.add_argument("--read-only", action="store_true")
    parser.add_argument("--reuse", action="store_true")
    options = parser.parse_args()
    if options.read_only and options.reuse:
        parser.error("--reuse only applies to --test-copy")
    try:
        asyncio.run(run(options.test_copy, options.reuse))
    finally:
        api.close()
