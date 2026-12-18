"""Blind two-bar delivery check. The key stays on disk until a response is committed."""

import argparse
import json
import secrets
import time
from pathlib import Path
import numpy as np
import soundfile as sf

SR = 24000


def voice(kind, freq=110):
    t = np.arange(SR // 2) / SR
    noise = np.random.default_rng(104).normal(0, 1, len(t))
    if kind == "kick":
        return (
            0.56
            * np.sin(2 * np.pi * (52 * t - 2.9 * np.exp(-43 * t)))
            * np.exp(-10 * t)
        )
    if kind == "snare":
        return (0.24 * np.sin(2 * np.pi * 189 * t) + 0.19 * noise) * np.exp(-16 * t)
    if kind == "hat":
        return 0.048 * np.diff(noise, prepend=0) * np.exp(-65 * t)
    return (
        0.15
        * (np.sin(2 * np.pi * freq * t) + 0.4 * np.sin(4 * np.pi * freq * t))
        * np.exp(-6 * t)
    )


def phrase(skip=None):
    out = np.zeros(SR * 4)
    for beat in range(8):
        i = beat * SR // 2
        for kind in ["snare" if beat % 2 else "kick", "keys"]:
            if skip != (kind, beat):
                out[i : i + SR // 2] += voice(
                    kind, [220, 330, 392, 294, 220, 330, 392, 294][beat]
                )
        out[i : i + SR // 2] += voice("hat")
        out[i + SR // 4 : i + SR // 2] += voice("hat")[: SR // 4]
    return out


def seal(folder, original, changed, change, rate):
    folder.mkdir(parents=True, exist_ok=False)
    order = secrets.randbelow(2)
    for i, label in enumerate("AB"):
        sf.write(
            folder / (label + ".wav"),
            changed if i == order else original,
            rate,
            subtype="PCM_16",
        )
    (folder / "key.json").write_text(
        json.dumps(dict(changed="AB"[order], change=change, ready=time.time()))
    )


def new(folder):
    kind = secrets.choice(["kick", "snare", "keys"])
    beat = secrets.choice(
        [i for i in range(1, 8) if kind == "keys" or (i % 2) == (kind == "snare")]
    )
    seal(
        folder,
        phrase(),
        phrase((kind, beat)),
        dict(missing=kind, bar=1 + beat // 4, beat=1 + beat % 4),
        SR,
    )


def reveal(folder, answer):
    with (folder / "answer.json").open("x") as f:
        json.dump(dict(answer=answer, submitted=time.time()), f)
    key = json.loads((folder / "key.json").read_text())
    print(
        answer, key, round(time.time() - key["ready"], 2), "seconds including delivery"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("--answer")
    a = p.parse_args()
    if a.answer:
        reveal(a.folder, a.answer)
    else:
        new(a.folder)
