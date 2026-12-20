"""Offline exercise. Keeps one simulator connection alive between musical checkpoints."""

import os
import asyncio
import sys
from pathlib import Path
from contextlib import contextmanager
from MCP_Server import fake_live, simulator
from bridge import Bridge
from listening import Range, compare, save, require
from groove import build, render


@contextmanager
def simulated(folder):
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    session = folder / "session.json"
    previous = os.environ.get("ABLETON_MCP_SESSION_FILE")
    require(
        not os.getenv("ABLETON_PORT") and not os.getenv("ABLETON_MCP_TOKEN"),
        "Unset bridge overrides before running the simulator",
    )
    os.environ["ABLETON_MCP_SESSION_FILE"] = str(session)
    try:
        with simulator.Simulator(simulator.free_port(), session) as sim:
            # FakeSong has no file_path. Give it a private identity sentinel, never a Live file.
            sentinel = folder / "identity.als"
            sentinel.write_text("simulator only")
            sim.song.file_path = str(sentinel)
            # The pinned stock kit models pad.chains but omits rack.chains.
            kit = sim.song.tracks[0].devices[0]
            if not hasattr(kit, "chains"):
                kit.chains = []
                for pad in kit.drum_pads:
                    if pad.chains:
                        chain = fake_live.FakeDrumChain()
                        chain.name, chain.in_note = pad.name, pad.note
                        pad.chains = [chain]
                        kit.chains.append(chain)
            b = Bridge(folder, sentinel)
            try:
                yield b, sim
            finally:
                b.close()
    finally:
        if previous is None:
            os.environ.pop("ABLETON_MCP_SESSION_FILE", None)
        else:
            os.environ["ABLETON_MCP_SESSION_FILE"] = previous


async def run(folder):
    with simulated(folder) as (b, sim):
        samples = folder / "samples"
        ids = await build(b, samples)
        save(folder / "readback.json", b.inspect())
        render(b, ids, samples, folder / "opening", Range(1, 8, 120))
        print(
            "Offline opening ready. Enter lane, bar and beat, e.g. Rim 4 4", flush=True
        )
        lane, bar, beat = input().split()
        bar = int(bar)
        start = 4 * (bar - 1) + float(beat) - 1
        span = Range(max(1, min(7, bar - 1)), 2, 120)
        track = ids[lane]
        old = b.notes(track, 0)
        (note,) = [n for n in old["notes"] if abs(n["start_time"] - start) < 0.001]
        render(b, ids, samples, folder / "A", span)
        ticket = b.change(track, 0, note["note_id"], True)
        try:
            render(b, ids, samples, folder / "B", span)
            print(compare(folder / "A", folder / "B", True), flush=True)
            print("Enter keep or revert. Anything else reverts.", flush=True)
            decision = input().strip()
        except BaseException:
            b.revert(ticket)
            raise
        if decision != "keep":
            b.revert(ticket)
            require(b.notes(track, 0) == old, "Rollback failed")
            decision = "revert"
        render(b, ids, samples, folder / "final", span)
        print(
            decision,
            compare(folder / ("A" if decision == "revert" else "B"), folder / "final"),
        )
        save(
            folder / "result.json",
            dict(
                mode="simulation",
                decision=decision,
                ticket=ticket,
                track=track,
                bar=bar,
                beat=beat,
                final=b.notes(track, 0),
            ),
        )


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]).resolve()))
