"""Compare independent MRecorder and resampling passes on the Study copy."""

import argparse
import asyncio
import json
from pathlib import Path
import time

import numpy as np
from scipy.signal import correlate
import soundfile as sf

import companion
import tap
from listening import Range, require


def compare_routes(streamed, reference):
    def read(take):
        return sf.read(Path(take["directory"]) / "range.wav", always_2d=True)

    x, rate = read(streamed)
    y, other = read(reference)
    require(
        rate == other and x.shape == y.shape and x.shape[1] == 2, "Different formats"
    )
    require(
        streamed["report"]["request"] == reference["report"]["request"],
        "Different requests",
    )
    energy = np.linalg.norm(x) * np.linalg.norm(y)
    require(np.isfinite(energy) and energy > 0, "Invalid or silent comparison")
    corr = sum(correlate(x[:, k], y[:, k], method="fft") for k in (0, 1))
    peak = int(np.argmax(corr))
    # Do not shift or normalize the audio before computing residuals.
    return dict(
        bar=streamed["report"]["request"]["bar"],
        route=streamed["report"].get("mode"),
        rate=rate,
        lag_frames=peak - len(x) + 1,
        zero_lag_correlation=float(corr[len(x) - 1] / energy),
        relative_error_db=float(
            20 * np.log10(max(1e-15, np.linalg.norm(x - y) / np.linalg.norm(y)))
        ),
        peak_error=float(np.max(np.abs(x - y))),
        full_scale=[
            v["report"]["requested"]["at_full_scale"] for v in (streamed, reference)
        ],
        takes=[Path(v["directory"]).parent.name for v in (streamed, reference)],
    )


async def run(session, bars, pre):
    b = companion.bind(companion.live(), session)
    require(
        not companion.pending(b)
        and b.notes(5, 0)["track"]["name"] == "Study Rim"
        and b.notes(8, 0)["track"]["name"] == "Study Glass",
        "Use the verified idle Study copy",
    )
    song = b.song()
    require(
        (song["tempo"], song["signature_numerator"], song["signature_denominator"])
        == (120, 4, 4),
        "Expected 120 BPM in 4/4",
    )
    spans = [Range(i, 1, 120, pre=pre) for i in bars]
    stamp = b.fingerprint()
    streamed = await tap.stream(b, spans)
    require(b.fingerprint() == stamp, "Changed after streaming")
    start = time.monotonic()
    refs = [await b.capture(s.bar, s.bars, s.pre, s.tail) for s in spans]
    elapsed = time.monotonic() - start
    require(b.fingerprint() == stamp, "Changed after resampling")
    return dict(
        stream_s=streamed["elapsed_s"],
        setup_s=streamed["setup_s"],
        resampling_s=round(elapsed, 3),
        pre=pre,
        comparisons=[
            compare_routes(a, r) for a, r in zip(streamed["takes"], refs, strict=True)
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    parser.add_argument(
        "--bars",
        nargs="+",
        type=int,
        choices=range(1, 9),
        default=[2, 4, 6, 8, 3, 5, 7, 2],
    )
    parser.add_argument("--pre", type=float, default=0)
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.session, args.bars, args.pre)), indent=2))
    finally:
        companion.close()
