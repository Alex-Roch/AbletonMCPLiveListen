"""Find the raw value whose Live display reads as asked. Reads only, never writes."""

import math
import re

from listening import require

NUMBER = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+|inf))\s*([a-zA-Z%°]*)\s*$", re.I)
SCALE = {
    "": ("", 1),
    "db": ("db", 1),
    "hz": ("hz", 1),
    "khz": ("hz", 1000),
    "ms": ("s", 0.001),
    "s": ("s", 1),
    "%": ("%", 1),
    "st": ("st", 1),
    "ct": ("ct", 1),
    "°": ("°", 1),
    "deg": ("°", 1),
    "l": ("pan", -1),
    "r": ("pan", 1),
}
POINTS = 24
ROUNDS = 6


def parse(text):
    """(number, unit family), or None when the text is not a plain quantity."""
    text = str(text).strip()
    if text.upper() == "C":
        return 0.0, "pan"
    # A compressor ratio reads "4.00 : 1", up to "inf : 1".
    text = re.sub(r"\s*:\s*1$", "", text.replace("\u2212", "-"))
    match = NUMBER.match(text)
    if not match or match[2].casefold() not in SCALE:
        return None
    unit, factor = SCALE[match[2].casefold()]
    return float(match[1]) * factor, unit


def shown(b, path, values):
    rows = b.client.send_command(
        "batch",
        dict(
            commands=[
                dict(
                    type="lom_call",
                    params=dict(path=path, method="str_for_value", args=[v]),
                )
                for v in values
            ]
        ),
    )["results"]
    require(
        len(rows) == len(values) and all(r["status"] == "success" for r in rows),
        "Live could not format this control",
    )
    return [str(r["result"]["result"]).strip() for r in rows]


def resolve(b, path, info, wanted):
    """Raw value for a display such as "-6 dB", "800 Hz", "25L" or a switch name."""
    low, high = float(info["min"]), float(info["max"])
    name = info["name"]
    if info.get("is_quantized"):
        count = round(high - low) + 1
        require(count <= 128, f"{name} has too many steps. Use a raw value")
        values = [low + i for i in range(count)]
        texts = shown(b, path, values)
        hits = [
            v
            for v, t in zip(values, texts)
            if t.casefold() == wanted.strip().casefold()
        ]
        require(
            len(hits) == 1,
            f"{name} has no '{wanted}'. Choose from {', '.join(texts[:24])}",
        )
        return hits[0]
    goal = parse(wanted)
    ends = shown(b, path, [low, high])
    limits = [parse(t) for t in ends]
    span = f"{name} shows {ends[0]} to {ends[1]}"
    # Many plug-in switches read Off and On but are not marked as stepped.
    if goal is None:
        for value, text in zip((low, high), ends):
            if text.casefold() == wanted.strip().casefold():
                return value
    require(
        goal is not None and not math.isnan(goal[0]), f"Cannot read '{wanted}'. {span}"
    )
    require(
        None not in limits,
        f"{span}, which is not a plain scale. Use parameter_scale and a raw value",
    )
    require(goal[1] in {u for _, u in limits}, f"Give a unit Live shows. {span}")
    target = goal[0]
    a, z = limits[0][0], limits[1][0]
    require(a != z, f"{name} cannot be set by display. Use a raw value")
    rising = z > a
    require(min(a, z) <= target <= max(a, z), f"'{wanted}' is out of range. {span}")
    if target in (a, z):
        return low if target == a else high
    left, right = low, high
    best = None
    for _ in range(ROUNDS):
        values = [left + (right - left) * i / POINTS for i in range(POINTS + 1)]
        read = [parse(t) for t in shown(b, path, values)]
        require(None not in read, f"{span}, with names in between. Use a raw value")
        numbers = [r[0] for r in read]
        require(
            all((y >= x) if rising else (y <= x) for x, y in zip(numbers, numbers[1:])),
            f"{name} does not move in one direction. Use parameter_scale and a raw value",
        )
        exact = [
            v
            for v, n in zip(values, numbers)
            if math.isclose(n, target, rel_tol=1e-9, abs_tol=1e-9)
        ]
        if exact:
            return exact[len(exact) // 2]
        i = next(
            k
            for k, n in enumerate(numbers[1:])
            if (n > target if rising else n < target)
        )
        best = min(
            ((abs(numbers[k] - target), values[k], numbers[k]) for k in (i, i + 1)),
        )
        left, right = values[i], values[i + 1]
    # The display is coarser than the request. Accept its nearest step only.
    require(
        best[0] <= max(0.02 * abs(target), 0.06),
        f"{name} has no display near '{wanted}'. {span}",
    )
    return best[1]
