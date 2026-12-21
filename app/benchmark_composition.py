"""Reversible public-MCP demo on the disposable 120 BPM Study fixture only."""

import argparse
import asyncio
import json
import time
import uuid

import companion as api
from listening import require


async def plan(call):
    # Read the actual study parts. No presets, generated media or fixed file paths.
    sources = [
        (await call("sampler_info", track=i))["sample"]["file_path"] for i in (4, 6)
    ]
    notes = (await call("clip_notes", track=7, clip=0, detail=True))["notes"]
    roots = [n["pitch"] for n in notes if n["start_time"] % 4 == 0]
    require(roots == [65, 64, 62, 59] * 2, "Unexpected study harmony")
    rhythm = []
    bass = []
    for i, root in enumerate(roots[:4]):
        start = 4 * i
        rhythm.extend(
            [
                [36, start + x, 0.2, vel]
                for x, vel in [(0, 114), (1.75, 86), (2.5 if i % 2 == 0 else 3.25, 104)]
            ]
        )
        rhythm.extend(
            [[42, start + 0.25 * j, 0.125, 65 if j % 4 == 2 else 34] for j in range(16)]
        )
        bass.extend(
            [
                [root - 36, start, 1.375, 92],
                [root - 24, start + 1.75, 0.25, 70],
                [root - 36, start + 2.5, 0.875, 86],
            ]
        )
    return [
        dict(op="set", field="tempo", value=132),
        *[dict(op="set", track=i, field="mute", value=True) for i in (4, 6, 7)],
        dict(
            op="part",
            alias="beats",
            instrument="Drum Rack",
            name="Pulse answers",
            bar=1,
            bars=4,
            repeat=2,
            pads=[
                dict(note=36, name="Pulse", path=sources[0]),
                dict(note=42, name="Air", path=sources[1]),
            ],
            notes=rhythm,
        ),
        dict(
            op="part",
            alias="bass",
            instrument="Operator",
            name="Low answers",
            bar=1,
            bars=4,
            repeat=2,
            notes=bass,
        ),
        dict(
            op="controls",
            track="bass",
            device=0,
            parameters=[
                dict(index=8, name="Tone", value=0.53),
                dict(index=4, name="Volume", value=0.54),
            ],
        ),
        dict(
            op="part",
            track=9,
            name="Tail study",
            bar=9,
            bars=4,
            repeat=5,
            notes=[
                [[60, 67, 72, 64][(i // 4) % 4], i / 4, 0.125, 65 if i % 4 == 2 else 34]
                for i in range(64)
            ],
        ),
    ]


async def run(session):
    async def call(tool, **args):
        result = await api.app.call_tool(tool, args)
        require(not result.is_error, result.content[0].text)
        return json.loads(result.content[0].text)

    status = await call("remix_status", overview=True)
    tracks = status["overview"]["tracks"]
    require(
        status.get("session") == session
        and not status["pending"]
        and status["song"]["tempo"] == 120
        and status["overview"]["meter"] == [4, 4]
        and [t["name"] for t in tracks[4:9]]
        == ["Study Pulse", "Study Rim", "Study Air", "Study Low", "Study Glass"]
        and not any(t["flags"] for t in tracks[4:9]),
        "Use the disposable saved study copy",
    )
    args = dict(
        session=session,
        operations=await plan(call),
        request_id=uuid.uuid4().hex,
        intent="Try a syncopated bass answer under the study chords",
    )
    start = time.monotonic()
    preview = await call("compose_batch", **args)
    middle = time.monotonic()
    args.update(revision=preview["revision"], dry_run=False)
    result = await call("compose_batch", **args)
    end = time.monotonic()
    print(json.dumps(result), flush=True)
    require(result["verified"], "Inspect recovery report")
    try:
        retry = await call("compose_batch", **args)
        require(retry["replayed"], "Check duplicate guard")
        take = await call("listen", session=session, bar=1, bars=4)
        print(
            json.dumps(
                dict(
                    preflight_s=round(middle - start, 3),
                    apply_s=round(end - middle, 3),
                    captures=1,
                    take=take,
                )
            ),
            flush=True,
        )
    finally:
        print(await call("rollback", session=session, ticket=result["ticket"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--test-copy", required=True)
    try:
        asyncio.run(run(p.parse_args().test_copy))
    finally:
        api.close()
