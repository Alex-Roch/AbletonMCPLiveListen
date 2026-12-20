"""Offline CPU profile of state validation on dense note and nested rack data."""

import json
from statistics import median
from time import perf_counter

from companion import Bridge
from listening import require


class Dense(Bridge):
    """Substitute read responses, without sockets or any Live commands."""

    def __init__(self):
        self.rows = [
            dict(
                note_id=i,
                pitch=48 + i % 24,
                start_time=i / 4,
                duration=0.25,
                velocity=90,
                probability=1.0,
                mute=False,
                velocity_deviation=0,
            )
            for i in range(1024)
        ]

    def inspect(self):
        def track(i):
            return {
                "$id": i,
                "name": str(i),
                "devices": [
                    {"$id": 100 + i, "class_name": "InstrumentGroupDevice", "depth": 3}
                ],
                "clips": [{"$id": 200 + i, "is_midi_clip": True}],
            }

        return dict(
            song={},
            tracks=[track(i) for i in range(32)],
            returns=[],
            main={"$id": 900, "devices": []},
        )

    def populate(self, jobs):
        for obj, key, _, _ in jobs:
            if key == "notes":
                value = [n.copy() for n in self.rows]
            elif key == "chains":
                value = [{"$id": obj["$id"] * 10, "depth": obj["depth"]}]
            elif key == "devices":
                depth = obj["depth"] - 1
                value = [
                    {
                        "$id": obj["$id"] + 1,
                        "class_name": "InstrumentGroupDevice" if depth else "Operator",
                        "depth": depth,
                    }
                ]
            elif key == "parameters":
                value = [
                    dict(name=str(i), value=0.5, automation_state=0) for i in range(32)
                ]
            else:
                value = {"value": 0.5, "automation_state": 0}
            obj[key] = value


def profile():
    b = Dense()
    target = (201, 43)
    expected = b.fingerprint(target), b.fingerprint()
    samples = []
    for _ in range(5):
        t = perf_counter()
        actual = b.fingerprint(target, include_full=True)
        samples.append(perf_counter() - t)
        require(actual == expected, "State validation differs")
    return dict(
        offline=True,
        notes=32768,
        tracks=32,
        rack_depth=3,
        median_ms=round(1000 * median(samples), 1),
        hashes=expected,
    )


if __name__ == "__main__":
    print(json.dumps(profile()))
