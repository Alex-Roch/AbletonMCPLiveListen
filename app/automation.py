"""Real-time Arrangement automation with a removable, neutral Utility lane."""

from math import isfinite
import time

from MCP_Server.transitions import points_value
from bridge import check_copy, path_for
from listening import require

# Live 12.4 Utility raw units. Output is attenuation only, never boost.
LIMITS = {"Balance": (-1, 1), "Output": (-1, 0)}


def validate(spec, span):
    name, points = spec["name"], spec["points"]
    require(
        name in LIMITS and 3 <= len(points) <= 64,
        "Choose Balance or Output with 3 to 64 points",
    )
    lo, hi = LIMITS[name]
    length = span.end - span.start
    require(
        points[0]["time"] == 0
        and points[-1]["time"] == length
        and points[0]["value"] == points[-1]["value"] == 0,
        "Start and finish at neutral at the audition boundaries",
    )
    prev = None
    for p in points:
        t, v = p["time"], p["value"]
        require(
            isfinite(v)
            and isfinite(t)
            and lo <= v <= hi
            and (prev is None or span.seconds(t - prev) >= 0.2),
            "Check raw range and allow 200 ms per segment",
        )
        prev = t
    require(max(abs(p["value"]) for p in points) >= 0.05, "No meaningful movement")
    spec.update(start=span.start, end=span.end)


def unarmed(b):
    tracks = b.get("live_set tracks", "can_be_armed arm implicit_arm")
    require(
        all(
            t["can_be_armed"] is False
            or (t["arm"] is False and t["implicit_arm"] is False)
            for t in tracks
        ),
        "Disarm tracks before recording automation",
    )


class Pass:
    """Limit the pinned record_automation tool to one owned parameter and transport."""

    def __init__(self, b, tx):
        self.b = b
        self.tx = tx
        self.started = False
        self.recording = False
        self.path = "id " + str(tx["lane"]["$id"])

    def send(self, kind, params, song, kwargs):
        b = self.b
        require(
            path_for(song) == b.expected
            and song["$id"] == self.tx["song"]
            and song["session_record"] is False,
            "Changed Set or Session recording",
        )
        live = params.get("path") == "live_set"
        start = kind == "lom_call" and live and params["method"] == "start_playing"
        stop = kind == "lom_call" and live and params["method"] == "stop_playing"
        toggle = kind == "lom_set" and live and params["property"] == "record_mode"
        if kind == "batch":
            check_copy(song, b.expected)
            require(
                not self.started
                and all(
                    x["type"] == "lom_get"
                    or (
                        x["type"] == "lom_set"
                        and x["params"]["path"] == "live_set"
                        and x["params"]["property"]
                        in (
                            "loop",
                            "punch_in",
                            "punch_out",
                            "session_automation_record",
                            "current_song_time",
                        )
                    )
                    for x in params["commands"]
                ),
                "Unexpected automation setup",
            )
        elif start:
            check_copy(song, b.expected)
            require(
                not self.started
                and song["session_automation_record"]
                and not song["loop"],
                "Unsafe automation start",
            )
            unarmed(b)
        elif toggle:
            if params["value"]:
                require(
                    self.started and song["is_playing"] and not song["record_mode"],
                    "Unexpected transport",
                )
                unarmed(b)
            elif not self.recording:
                require(not song["record_mode"], "Unowned recording")
                return {}
        elif stop:
            require(
                self.started and not song["record_mode"],
                "Refuse to stop unowned transport",
            )
        elif kind == "lom_set" and live:
            require(
                self.started
                and not song["record_mode"]
                and params["property"] == "current_song_time",
                "Unexpected song change",
            )
        else:
            require(
                self.recording
                and song["is_playing"]
                and song["record_mode"]
                and kind == "lom_set"
                and params["property"] == "value"
                and b.get(params["path"], "name")["$id"] == self.tx["lane"]["$id"],
                "Automation target changed",
            )
            params = dict(params, path=self.path)
        result = b.client.send_command(kind, params, **kwargs)
        if start or stop:
            self.started = start
        if toggle:
            self.recording = bool(params["value"])
        return result


async def record(b, tx):
    spec = tx["spec"]
    chain = b.get(
        "id " + str(tx["before"]["track"]["$id"]) + " devices", "name class_name"
    )
    require(
        chain[:-1] == tx["before"]["devices"]
        and chain[-1]["$id"] == tx["owned"]
        and chain[-1]["class_name"] == "StereoGain",
        "Utility placement changed",
    )
    params = b.get(
        "id " + str(tx["owned"]) + " parameters",
        "name is_enabled automation_state value",
    )
    ((index, p),) = [(i, p) for i, p in enumerate(params) if p["name"] == spec["name"]]
    require(
        p["is_enabled"] is True
        and p["automation_state"] == 0
        and abs(p["value"]) < 1e-6,
        "Need a fresh neutral Utility control",
    )
    tx["lane"] = p
    before = b.state()
    check_copy(before["song"], b.expected)
    unarmed(b)
    gate = Pass(b, tx)
    b.automation_pass = gate
    began = time.monotonic()
    try:
        tx["recorded"] = await b.tool(
            "record_automation",
            track=spec["track"],
            device=len(chain) - 1,
            parameter=index,
            start=spec["start"],
            end=spec["end"],
            points=spec["points"],
            normalized=False,
            hold=False,
        )
    finally:
        b.automation_pass = None
        b.verify_restore(before)
    tx["write_seconds"] = round(time.monotonic() - began, 3)
    require(
        tx["recorded"]["points"] >= 3 and tx["recorded"]["parameter"] == spec["name"],
        "No automation recorded",
    )


def verify_playback(tx):
    spec = tx["spec"]
    rows = tx["playback"]
    window = [
        (beat - spec["start"], value)
        for beat, value in rows
        if spec["start"] <= beat <= spec["end"]
    ]
    expected = [points_value(spec["points"], t) for t, v in window]
    peak = max(abs(p["value"]) for p in spec["points"])
    require(
        len(window) >= 3
        and max(abs(v) for t, v in window) >= peak * 0.45
        and sum(abs(v - x) for (t, v), x in zip(window, expected)) / len(window)
        < peak * 0.30,
        "Playback did not confirm the requested envelope",
    )
