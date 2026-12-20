"""Compare listening to a section then testing a shorter change on the Study copy."""

import argparse
import asyncio
import json
from pathlib import Path
import time

import numpy as np
import soundfile as sf
import companion as api
from listening import require


async def run(session):
    status = await api.remix_status(overview=True)
    require(
        status.get("session") == session
        and not status["protected"]
        and not status["pending"],
        "Use the idle verified Study copy",
    )
    b = api.bind(api.live(), session)
    notes = b.notes(5, 0)
    require(
        notes["track"]["name"] == "Study Rim"
        and b.notes(8, 0)["track"]["name"] == "Study Glass"
        and status["song"]["tempo"] == 120
        and status["overview"]["meter"] == [4, 4],
        "Use the 120 BPM Study fixture",
    )
    stamp = b.fingerprint()

    async def call(name, **kw):
        r = await api.app.call_tool(name, dict(session=session, **kw))
        return json.loads(r.content[0].text)

    start = time.monotonic()
    context = await call("listen", bar=1, bars=8, reuse=True)
    middle = time.monotonic()
    trial = await call(
        "try_mute",
        track=5,
        clip=0,
        note_id=notes["notes"][1]["note_id"],
        bar=1,
        bars=2,
        reuse=True,
        intent="Benchmark the opening rim dropout, then restore.",
    )
    measured = time.monotonic()
    await call("rollback", ticket=trial["ticket"])
    end = time.monotonic()
    require(
        b.fingerprint() == stamp and b.notes(5, 0) == notes and not api.pending(b),
        "Study state changed",
    )

    def read(take):
        return sf.read(
            Path(b.folder) / take["take"] / "audio" / "range.wav", always_2d=True
        )

    a, rate = read(trial["a"])
    x, sr = read(context)
    require(
        rate == sr and a.shape == (4 * sr, 2) and x.shape == (16 * sr, 2),
        "Unexpected capture shape",
    )
    identical = np.array_equal(x[: len(a)], a)
    if trial["a"]["reused"]:
        require(identical, "Cached baseline differs")
    require(not trial["b"]["reused"], "B must be fresh")
    return dict(
        context=context,
        pair=trial,
        listen_s=round(middle - start, 3),
        trial_s=round(measured - middle, 3),
        rollback_s=round(end - measured, 3),
        total_s=round(end - start, 3),
        rate=rate,
        identical=identical,
        restored=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--test-copy", required=True)
    try:
        print(json.dumps(asyncio.run(run(p.parse_args().test_copy))))
    finally:
        api.close()
