"""One authenticated upstream client shared by inspection, edits and captures."""

import json
import time
import uuid
import retention
from pathlib import Path
import anyio
from mcp.server.mcpserver import MCPServer
from MCP_Server import connection, extended_tools, journal
from listening import Range, require, save, excerpt, ready, digest
from mcp.server.mcpserver.exceptions import ToolError

SONG = "file_path tempo signature_numerator signature_denominator is_playing record_mode session_record session_automation_record arrangement_overdub punch_in punch_out back_to_arranger loop loop_start loop_length current_song_time start_time metronome"
TRACK = "name is_foldable mute solo arm implicit_arm can_be_armed current_monitoring_state input_routing_type input_routing_channel output_routing_type output_routing_channel"
SONG += " re_enable_automation_enabled"
CLIP = "name start_time end_time start_marker end_marker loop_start loop_end looping is_midi_clip muted is_recording"
VIEW = "selected_track selected_scene highlighted_clip_slot detail_clip"


TIMES = "start_time end_time start_marker end_marker loop_start loop_end".split()


# Live's script remembers 4096 object IDs and drops the oldest. A plug-in-heavy
# Set has more parameters than that, so listing them with IDs would push out the
# tracks and clips a scan still has to read. populate never needs these by ID.
UNNUMBERED = (" parameters", " warp_markers")

STOP_S = 60  # how long to keep trying to stop a take when Live has stalled
RETRY_S = 0.5


def read(path, fields, ids=True):
    params = dict(path=path, properties=fields.split())
    return params if ids else dict(params, ids=False)


CONTROL = "value automation_state is_enabled"


def steady(device):
    """Forget values that something else in the Set is driving.

    Live disables a control while a Macro or a modulator such as the Max LFO
    owns it. Nobody can edit it by hand, and it can move while Live is stopped,
    so its momentary value says nothing about a change. Its driver, name and
    disabled state still count.
    """
    rows = device.get("parameters", [])
    for row in rows:
        still(row)
    # A modulated Device On also flips the device's activity.
    if rows and rows[0].get("name") == "Device On" and "value" not in rows[0]:
        device.pop("is_active", None)
    for chain in device.get("chains", []):
        for child in chain.get("devices", []):
            steady(child)


def still(control):
    if control.get("is_enabled") is False:
        control.pop("value", None)
    else:
        control.pop("is_enabled", None)


def changes(old, new, where=()):
    """Name what differs between two scans, for a refusal someone can act on."""
    if isinstance(old, dict) and isinstance(new, dict):
        name = new.get("name") or old.get("name")
        inner = (*where, name) if isinstance(name, str) else where
        for k in dict.fromkeys([*old, *new]):
            if old.get(k) != new.get(k):
                yield from changes(old.get(k), new.get(k), (*inner, k))
    elif (
        isinstance(old, list)
        and isinstance(new, list)
        and len(old) == len(new)
        and all(isinstance(x, dict) for x in old + new)
    ):
        for x, y in zip(old, new):
            if x != y:
                yield from changes(x, y, where[:-1])
    elif isinstance(old, list) and isinstance(new, list):
        yield " > ".join(where) + f": {len(old)} to {len(new)} items"
    else:
        yield " > ".join(where) + f": {str(old)[:40]} to {str(new)[:40]}"


def settle(clip, source):
    """Drop float noise. Live rewrites an unwarped clip's times when a neighbour lands."""
    if isinstance(source, dict) and source.get("warping") is False:
        for k in TIMES:
            if isinstance(clip.get(k), float):
                clip[k] = round(clip[k], 9)


def idle(s):
    for key in "is_playing record_mode session_record back_to_arranger punch_in punch_out".split():
        require(s.get(key) is False, "Stop first and check " + key)


def path_for(s):
    p = s.get("file_path")
    require(
        isinstance(p, str) and p and Path(p).is_absolute(), "Unsaved or unknown Set"
    )
    path = Path(p).resolve(strict=True)
    require(
        path.suffix.lower() == ".als" and path.is_file(), "Expected an existing Set"
    )
    return path


def check_copy(s, expected):
    idle(s)
    require(
        expected is not None
        and path_for(s) == expected
        and expected.stat().st_nlink == 1,
        "Wrong live_set.file_path or hard link. Open the designated saved copy.",
    )


def stable(v):
    if isinstance(v, dict):
        return {
            k: stable(x)
            for k, x in v.items()
            if k != "$id" or v.get("$type") not in ("RoutingType", "RoutingChannel")
        }
    if isinstance(v, list):
        return list(map(stable, v))
    return v


class Bridge:
    automation_pass = None
    observe_lane = None
    seen = {}
    standins = {}  # while a rollback is verified, records of clips Live renumbered
    parts = {}  # during a mix report, the tracks to record by their stand-in name

    def __init__(self, folder=None, expected=None):
        self.folder = folder
        self.expected = expected
        self.taking = False
        require(
            connection.session_token(),
            "Live is not ready. Wait if it is starting, or open it with the AbletonMCP "
            "control surface selected. Then call remix_status.",
        )
        self.client = connection.AbletonConnection("127.0.0.1", connection.live_port())
        require(self.client.connect(), self.client.last_error or "Bridge unavailable")
        if (
            self.client.protocol != 2
            or (self.client.script_info or {}).get("script_version") != "2.2.0"
        ):
            self.close()
            raise RuntimeError("Unexpected protocol or Remote Script")
        self.inner = MCPServer("pinned-live")
        extended_tools.register(self.inner, lambda: self)

    def close(self):
        self.client.disconnect()

    def get(self, path, properties):
        result = self.client.send_command("lom_get", read(path, properties))
        if "items" in result:
            require(
                result["length"] == len(result["items"]),
                "Incomplete Live list at " + path,
            )
            return result["items"]
        return result

    def song(self):
        return self.get("live_set", SONG)

    def send_command(self, kind, params, **kwargs):
        """Intercept the pinned server's commands without forking the Remote Script."""
        steps = (
            params.get("commands", [])
            if kind == "batch"
            else [dict(type=kind, params=params)]
        )
        if self.client.sock is None:
            # While a take runs, only its stop may reach Live again. Removing the
            # recorders or arming tracks before that would record over the song.
            stopping = any(x["params"].get("method") == "stop_playing" for x in steps)
            require(
                self.taking and (stopping or not self.owns_transport),
                "Lost Live connection. Inspect before retrying.",
            )
            self.reconnect(STOP_S if stopping else 0)
        if self.parts:
            for name, part in self.parts.items():
                if kind == "lom_get" and params == dict(
                    path=part["path"], properties=["name"]
                ):
                    return dict(name=name)
            for x in steps:
                if x["params"].get("property") == "input_routing_type":
                    self.route(x["params"])
        creating = starting = False
        if not journal.is_read_only(kind, params):
            s = self.song()
            if self.automation_pass is not None:
                return self.automation_pass.send(kind, params, s, kwargs)
            if self.taking:
                require(
                    path_for(s) == self.expected and s["$id"] == self.song_id,
                    "Set changed",
                )
                creating = any(
                    x["params"].get("method") == "create_audio_track" for x in steps
                )
                starting = any(
                    x["params"].get("method") == "start_playing" for x in steps
                )
                if not self.owns_transport:
                    # Upstream would otherwise stop a transport started after preflight.
                    idle(s)
                    require(
                        not any(
                            x["params"].get("method") == "stop_playing" for x in steps
                        ),
                        "No owned transport to stop",
                    )
                else:
                    require(
                        s.get("session_record") is False,
                        "Session recording in progress",
                    )
                if creating:
                    idle(s)
                    require(not self.temp, "Unexpected second recorder")
                    params = dict(params, stop_on_error=True)
                if starting:
                    tracks = self.get("live_set tracks", TRACK)
                    mine = [t for t in tracks if t["$id"] in self.temp]
                    inputs = [p["name"] for p in self.parts.values()] + ["Resampling"]
                    require(
                        sorted(
                            str(t["input_routing_type"].get("display_name"))
                            for t in mine
                        )
                        == sorted(inputs)
                        and all(
                            t["arm"] is True and t["current_monitoring_state"] == 2
                            for t in mine
                        ),
                        "Unsafe recording input",
                    )
                    for t in tracks:
                        if t["$id"] not in self.temp and t["can_be_armed"] is not False:
                            require(
                                t["arm"] is False and t["implicit_arm"] is False,
                                "Other track armed",
                            )
                if kind == "lom_call" and params.get("method") == "delete_track":
                    target = self.get(
                        "live_set tracks " + str(params["args"][0]), "name"
                    )
                    require(
                        target["$id"] in self.temp,
                        "Refusing to delete an unverified track",
                    )
            else:
                check_copy(s, self.expected)
        if starting:
            self.owns_transport = True
        result = self.client.send_command(kind, params, **kwargs)
        if (
            self.taking
            and self.observe_lane is not None
            and self.owns_transport
            and kind == "lom_get"
            and params.get("path") == "live_set"
            and result.get("is_playing")
            and "current_song_time" in result
        ):
            lane, samples = self.observe_lane
            value = self.get("id " + str(lane), "value")["value"]
            samples.append([result["current_song_time"], value])
        if self.taking and any(
            x["params"].get("method") == "stop_playing" for x in steps
        ):
            self.owns_transport = False
        if creating:
            rows = result["results"]
            require(
                len(rows) == 2 * len(self.parts) + 2
                and all(x["status"] == "success" for x in rows),
                "Track creation failed. Inspect the disposable Set.",
            )
            for row in rows[1::2]:
                new = row["result"]["$id"]
                require(
                    new not in self.pre_ids, "Existing track cannot be used as recorder"
                )
                self.temp[new] = None
        if self.taking and kind == "batch":
            homes = {f"id {i} arrangement_clips": i for i in self.temp}
            for step, row in zip(steps, result["results"]):
                if step["params"].get("path") in homes:
                    items = row.get("result", {}).get("items", [])
                    if items:
                        self.temp[homes[step["params"]["path"]]] = items[-1]
        return result

    def reconnect(self, patience):
        """Reach the same running Live again after it stopped answering in a take."""
        deadline = time.monotonic() + patience
        while not self.client.connect():
            require(
                time.monotonic() < deadline,
                "Lost Live connection. Inspect before retrying.",
            )
            time.sleep(RETRY_S)
        if connection.session_token() != self.launch:
            # Object IDs start over, so a recorder's could now be a track of the song.
            self.client.disconnect()
            require(False, "Live restarted during the take. Inspect before retrying.")

    def route(self, params):
        """Point a recorder at its track by position, since tracks may share a name."""
        value = str((params.get("value") or {}).get("$ref", ""))
        where, _, name = value.rpartition(" ")
        part = self.parts.get(name.strip("'\""))
        if part is None or not where.endswith(" available_input_routing_types"):
            return
        rows = self.get(where, "display_name")
        found = [i for i, r in enumerate(rows) if r["display_name"] == part["name"]]
        # Live fills this list late. A missing entry makes upstream ask again.
        if len(found) == part["of"]:
            params["value"] = {"$ref": f"{where} {found[part['nth']]}"}

    async def tool(self, name, **args):
        result = await self.inner.call_tool(name, args)
        return json.loads(result.content[0].text)

    def read_many(self, requests, unnumbered=()):
        """Bound each main-thread batch. No writes or arbitrary methods.

        Lists whose path ends in one of unnumbered come back without IDs.
        """
        unnumbered = tuple(unnumbered)
        out = []
        # Keep large note/parameter replies bounded. Small property reads can
        # share a tick instead of paying for another trip to Live.
        i = 0
        while i < len(requests):
            end = i
            budget = 32
            while end < len(requests):
                path, fields = requests[end]
                cost = 2 if not fields or path.endswith(" parameters") else 1
                if cost > budget:
                    break
                budget -= cost
                end += 1
            chunk = requests[i:end]
            i = end
            commands = [
                dict(
                    type="lom_get",
                    params=read(p, fields, ids=not p.endswith(unnumbered)),
                )
                if fields
                else dict(type="clip_get_notes", params=dict(clip_path=p))
                for p, fields in chunk
            ]
            rows = self.client.send_command("batch", dict(commands=commands))["results"]
            # Live stops at the first refused read, so its row comes last.
            require(
                len(rows) == len(chunk) or (rows and rows[-1]["status"] != "success"),
                "Incomplete Live batch",
            )
            for (path, fields), row in zip(chunk, rows):
                require(
                    row["status"] == "success",
                    f"Live refused to read {path}: {row.get('message')}",
                )
                value = row["result"]
                if not fields:
                    value = value["notes"]
                elif "items" in value:
                    require(
                        value["length"] == len(value["items"]),
                        "Incomplete Live list at " + path,
                    )
                    value = value["items"]
                out.append(value)
        return out

    def state(self):
        return dict(
            zip(
                ("song", "tracks", "returns", "main", "view"),
                self.read_many(
                    [
                        ("live_set", SONG),
                        ("live_set tracks", TRACK),
                        ("live_set return_tracks", TRACK),
                        ("live_set master_track", TRACK),
                        ("live_set view", VIEW),
                    ]
                ),
                strict=True,
            )
        )

    def populate(self, jobs):
        rows = self.read_many(
            [(path, fields) for _, _, path, fields in jobs], UNNUMBERED
        )
        for (obj, key, _, _), value in zip(jobs, rows, strict=True):
            obj[key] = value

    def inspect(self, track=None):
        if track is None:
            state = self.state()
            owners = state["tracks"] + state["returns"] + [state["main"]]
        else:
            require(track >= 0, "Use a nonnegative track index")
            owners = [self.get(f"live_set tracks {track}", TRACK)]
            state = {"tracks": owners}
        jobs = []
        for i, t in enumerate(owners):
            p = "id " + str(t["$id"])
            jobs.extend(
                [
                    (t, "devices", p + " devices", "name class_name is_active"),
                    (t, "sends", p + " mixer_device sends", "name value is_enabled"),
                ]
            )
            if i < len(state["tracks"]):
                t["clips"] = []
                if t.get("is_foldable") is not True:
                    jobs.append((t, "clips", p + " arrangement_clips", CLIP))
        self.populate(jobs)
        for t in owners:
            for send in t["sends"]:
                if send.get("is_enabled") is not False:
                    send.pop("is_enabled", None)
        return state if track is None else owners[0]

    def fingerprint(
        self, target=None, *, expected_view=None, configuring=None, include_full=False
    ):
        """Hash visible state. Opaque plug-in state still needs an exclusive pass."""
        # The cache key must include the mute. The independent guard omits
        # just that target, so it can detect other changes during the trial.
        state = self.scan(expected_view=expected_view, configuring=configuring)
        full = digest(state) if include_full else None
        if target:
            for t in state["tracks"]:
                for c in t["clips"]:
                    if target == (c["$id"], None):
                        c.pop("muted", None)
                    if target[0] != c["$id"] or target[1] is None:
                        continue
                    for n in c.get("notes", []):
                        if target[1] == n.get("note_id"):
                            n.pop("mute", None)
        stamp = digest(state)
        self.remember(stamp, state)
        return (stamp, full) if include_full else stamp

    def remember(self, stamp, state):
        self.seen = {**dict(list(self.seen.items())[-3:]), stamp: state}

    def explain(self, expected, now):
        """What moved since a scan this process still holds. Empty otherwise."""
        if expected not in self.seen or now not in self.seen:
            return ""
        rows = list(changes(self.seen[expected], self.seen[now]))
        more = f" and {len(rows) - 3} more" if len(rows) > 3 else ""
        return " Changed: " + "; ".join(rows[:3]) + more + "."

    def scan(self, *, expected_view=None, configuring=None):
        """The visible state behind a fingerprint, for comparing two moments."""
        state = self.inspect()
        if expected_view is not None:
            state["view"] = expected_view
        for field in ("current_song_time", "start_time"):
            state["song"].pop(field, None)
        jobs = []
        for t in state["tracks"] + state["returns"] + [state["main"]]:
            p = "id " + str(t["$id"])
            for param in ("volume", "panning"):
                jobs.append((t, param, p + " mixer_device " + param, CONTROL))
            for device in t["devices"]:
                if configuring is None or device["$id"] != configuring:
                    jobs.append(
                        (
                            device,
                            "parameters",
                            "id " + str(device["$id"]) + " parameters",
                            "name " + CONTROL,
                        )
                    )
            for c in t.get("clips", []):
                path = "id " + str(c["$id"])
                if c["is_midi_clip"] is True:
                    jobs.append((c, "notes", path, None))
                else:
                    jobs.append(
                        (
                            c,
                            "source",
                            path,
                            "file_path gain pitch_coarse pitch_fine warping warp_mode",
                        )
                    )
        self.populate(jobs)
        for t in state["tracks"]:
            for c in t["clips"]:
                settle(c, c.get("source"))
        # A human can move a warp anchor without changing a clip boundary.
        # Include the map in the baseline key and rollback checks.
        maps = [
            (clip, "markers", f"id {clip['$id']} warp_markers", "beat_time sample_time")
            for track in state["tracks"]
            for clip in track.get("clips", [])
            if clip.get("source", {}).get("warping") is True
        ]
        from samplers import fingerprint_samples

        self.media_paths = fingerprint_samples(self, state["tracks"], maps)
        for t in state["tracks"] + state["returns"] + [state["main"]]:
            for control in (t["volume"], t["panning"], *t["sends"]):
                still(control)
            for device in t["devices"]:
                steady(device)
        self.media_paths.extend(
            c["source"].get("file_path")
            for t in state["tracks"]
            for c in t["clips"]
            if "source" in c
        )
        self.random_notes = any(
            n.get("probability", 1) != 1 or n.get("velocity_deviation", 0) != 0
            for t in state["tracks"]
            for c in t["clips"]
            for n in c.get("notes", [])
        )
        state = stable(state)
        if self.standins:
            for t in state["tracks"]:
                t["clips"] = [self.standins.get(c["$id"], c) for c in t["clips"]]
            detail = state["view"].get("detail_clip") or {}
            if detail.get("$id") in self.standins:
                detail["$id"] = self.standins[detail["$id"]]["$id"]
        return state

    def notes(self, track, clip, whole=False):
        require(track >= 0 and clip >= 0, "Use nonnegative track and clip indices")
        path = f"live_set tracks {track}"
        t, c = self.read_many(
            [(path, "name"), (f"{path} arrangement_clips {clip}", CLIP)]
        )
        require(c.get("is_recording") is False, "Recording or unverified clip")
        if whole and c["is_midi_clip"] is False:
            src = self.get(
                "id " + str(c["$id"]), "file_path gain pitch_coarse pitch_fine warping"
            )
            return dict(track=t, clip=c, audio=src)
        require(
            c["is_midi_clip"] is True and c["is_recording"] is False,
            "Need stopped MIDI clip",
        )
        raw = self.client.send_command(
            "clip_get_notes", dict(clip_path=f"id {c['$id']}")
        )
        return dict(track=t, clip=c, notes=raw["notes"])

    def change(self, track, clip, note_id, mute, undo=None):
        s = self.song()
        check_copy(s, self.expected)
        whole = note_id is None
        before = self.notes(track, clip, whole)
        after = json.loads(json.dumps(before))
        if whole:
            require(
                type(mute) is bool
                and after["clip"]["muted"] is not mute
                and type(after["clip"]["muted"]) is bool,
                "No unique clip change",
            )
            after["clip"]["muted"] = mute
        else:
            hits = [n for n in after["notes"] if n["note_id"] == note_id]
            require(
                len(hits) == 1 and type(mute) is bool and hits[0]["mute"] != mute,
                "No unique note change",
            )
            hits[0]["mute"] = mute
        tx = dict(
            set=str(self.expected),
            song=s["$id"],
            track=track,
            clip=clip,
            note_id=note_id,
            before=before,
            after=after,
        )
        if undo:
            require(
                undo["set"] == tx["set"]
                and undo["song"] == tx["song"]
                and undo["after"] == before
                and undo["before"] == after,
                "Conflict. Do not overwrite subsequent edits.",
            )
            if "undoes" not in undo:  # undoing an undo makes the edit again
                tx["undoes"] = undo["ticket"]
        ticket = uuid.uuid4().hex
        save(self.folder / (ticket + ".json"), tx)
        require(
            self.notes(track, clip, whole) == before and self.song()["$id"] == s["$id"],
            "Clip or Set changed",
        )
        path = f"id {before['clip']['$id']}"
        if whole:
            result = self.send_command(
                "lom_set", dict(path=path, property="muted", value=mute)
            )
            ok = result.get("value") is mute
        else:
            result = self.send_command(
                "clip_write_notes",
                dict(
                    clip_path=path,
                    mode="modify",
                    notes=[dict(note_id=note_id, mute=mute)],
                ),
            )
            ok = result.get("modified") == 1
        require(
            ok and self.notes(track, clip, whole) == after,
            "Edit verification failed. Inspect ticket " + ticket,
        )
        return ticket

    def revert(self, ticket):
        token = uuid.UUID(ticket).hex
        tx = json.loads((self.folder / (token + ".json")).read_text())
        tx["ticket"] = token
        if tx["note_id"] is None:
            return self.change(
                tx["track"], tx["clip"], None, tx["before"]["clip"]["muted"], tx
            )
        note = next(n for n in tx["before"]["notes"] if n["note_id"] == tx["note_id"])
        return self.change(tx["track"], tx["clip"], tx["note_id"], note["mute"], tx)

    def verify_restore(self, before, strict=True):
        """Put the view back and compare. strict=False accepts one Live cannot restore.

        Detail View cannot be closed from here, for one. After an undo the music
        is what counts, so a clip the user has opened since may stay open.
        """
        now = self.state()
        check_copy(now["song"], self.expected)
        # Do not impose old mixer/routing on a possible human edit.
        for name in ("tracks", "returns", "main"):
            require(
                stable(before[name]) == stable(now[name]),
                "State changed during capture. Inspect " + name,
            )
        view = now["view"]

        def select():
            wanted, current = before["view"]["selected_track"], view["selected_track"]
            if (
                current != wanted
                and isinstance(wanted, dict)
                and isinstance(current, dict)
            ):
                extended_tools.select_again(
                    current["$id"], wanted["$id"], extended_tools.batch
                )
                return self.get("live_set view", VIEW)
            return view

        view = select()
        # Selecting a different track can clear detail_clip. Restore it last.
        for k in ("selected_scene", "highlighted_clip_slot", "detail_clip"):
            val = before["view"][k]
            if isinstance(val, dict) and "$id" in val and val != view[k]:
                self.send_command(
                    "lom_set",
                    dict(
                        path="live_set view",
                        property=k,
                        value=extended_tools.ref("id " + str(val["$id"])),
                    ),
                )
                view = self.get("live_set view", VIEW)
        # Opening a clip selects its track, though another one was selected.
        select()
        now = self.state()
        for key in ("current_song_time", "start_time"):
            if abs(before["song"][key] - now["song"][key]) < 0.001:
                now["song"][key] = before["song"][key]
        if not strict:
            now["view"] = before["view"]
        moved = list(changes(stable(before), stable(now)))
        require(
            stable(before) == stable(now),
            "Live did not return to its state before the recording. Changed: "
            + "; ".join(moved[:3]),
        )

    def budget_files(self):
        yield from self.folder.rglob("*")
        if getattr(self, "external_copy", False):
            # Shared project media belongs to the artist. Count our recordings.
            for record in self.folder.glob("*/recorded.json"):
                path = Path(json.loads(record.read_text(encoding="utf8"))["file_path"])
                yield path
        else:
            yield from self.expected.parent.rglob("*")

    def audio_bytes(self):
        return sum(
            p.stat().st_size
            for p in self.budget_files()
            if p.suffix.lower() in (".wav", ".aif", ".aiff", ".flac") and p.is_file()
        )

    async def capture(self, bar, bars, pre=1, tail=0, *, restore_view=None):
        before = self.state()
        composed = getattr(self, "composed_view", None)
        if composed and composed[:2] == (before["song"]["$id"], before["view"]):
            if restore_view is None or restore_view == before["view"]:
                restore_view = composed[2]
        if restore_view is not None:
            # Creating an Arrangement clip opens it in Detail View. Live cannot
            # set detail_clip to None. Deleting the temporary recorder clears it.
            before["view"] = restore_view
        s = before["song"]
        check_copy(s, self.expected)
        span = Range(
            bar,
            bars,
            s["tempo"],
            (s["signature_numerator"], s["signature_denominator"]),
            pre,
            tail,
        )
        require(
            self.audio_bytes() + (span.seconds(span.length) + 4) * 192000 * 8 * 5
            <= 512 * 1024**2,
            "Audio budget reached. Archive this run before continuing.",
        )
        run = self.folder / uuid.uuid4().hex
        run.mkdir()
        previous = retention.inventory(self)
        save(run / "before.json", before)
        start = time.monotonic()
        data = await self.record(
            before,
            run,
            "render_and_analyze",
            source="master",
            start_beat=span.first,
            length_beats=span.length,
            keep_track=False,
        )
        (self.recorded,) = self.temp.values()
        if data is None:
            data = {"file": self.recorded["file_path"], "reopened": True}
        require(
            Path(self.recorded["file_path"]).samefile(data["file"]),
            "File/clip mismatch",
        )
        save(run / "recorded.json", self.recorded)
        beats = self.recorded["end_time"] - self.recorded["start_time"]
        verified = ready(Path(data["file"]), 10, span.seconds(beats))
        if data.get("reopened"):
            extended_tools.check_recording("master", data["file"], beats, span.length)
        elapsed = time.monotonic() - start
        info = excerpt(
            data["file"],
            span,
            run / "audio",
            self.recorded["start_time"],
            elapsed,
            "Live",
            verified=verified,
        )
        retention.record(self, run, info, previous)
        return dict(directory=str(run / "audio"), report=info)

    async def record(self, before, run, tool, **args):
        """One real-time pass of an upstream recorder, with the Set checked after it.

        self.temp holds the clip on each temporary track. None means that Live
        still held a finished file when upstream tried to open it.
        """
        self.temp = {}
        self.pre_ids = {t["$id"] for t in before["tracks"]}
        self.song_id = before["song"]["$id"]
        self.owns_transport = False
        self.launch = connection.session_token()
        self.taking = True
        # The companion serializes capture on its one upstream connection.
        # Check duration and stability after recorder removal on Windows.
        previous_settle = extended_tools.SETTLE_S
        extended_tools.SETTLE_S = min(previous_settle, 0.05)
        try:
            data = await self.tool(tool, **args)
        except ToolError as exc:
            # A stable-size Live WAV may still have an exclusive Windows writer.
            # Only recover this specific post-stop read failure after upstream cleanup.
            if (
                "Could not read the recording of " not in str(exc)
                or not self.temp
                or None in self.temp.values()
            ):
                raise
            data = None
        finally:
            extended_tools.SETTLE_S = previous_settle
            self.taking = False
            with anyio.CancelScope(shield=True):
                require(
                    not self.owns_transport,
                    "Live stopped answering during a take and may still be recording. "
                    "Stop it in Live, delete the tracks named MCP Rec and arm your own "
                    "again. Then call remix_status, and rollback if a trial edit is "
                    "still there.",
                )
                save(run / "after.json", self.state())
                self.verify_restore(before)
                self.composed_view = None
        return data

    async def capture_parts(self, bar, bars, parts):
        """Main and several tracks in one pass: the usual take, and a file per part.

        parts maps a stand-in name to the track's path, its name, and which of
        the inputs with that name it is.
        """
        before = self.state()
        s = before["song"]
        check_copy(s, self.expected)
        meter = (s["signature_numerator"], s["signature_denominator"])
        span = Range(bar, bars, s["tempo"], meter, 0.5, 0)
        size = (span.seconds(span.length) + 4) * 192000 * 8 * 5
        size += (span.seconds(span.length) + 4) * 48000 * 8 * len(parts)
        require(
            self.audio_bytes() + size <= 1024**3,
            "Audio budget reached. Archive this run before continuing.",
        )
        run = self.folder / uuid.uuid4().hex
        run.mkdir()
        previous = retention.inventory(self)
        save(run / "before.json", before)
        start = time.monotonic()
        self.parts = parts
        try:
            await self.record(
                before,
                run,
                "capture_stems",
                tracks=[p["ask"] for p in parts.values()],
                start_beat=span.first,
                length_beats=span.length,
                include_master=True,
            )
        finally:
            self.parts = {}
        clips = dict(zip([*parts, "Main"], self.temp.values(), strict=True))
        lengths = {}
        for name, clip in clips.items():
            require(
                abs(clip["start_time"] - span.first) < 0.001,
                "Unexpected recording start",
            )
            beats = clip["end_time"] - clip["start_time"]
            lengths[name] = ready(Path(clip["file_path"]), 10, span.seconds(beats))
            extended_tools.check_recording(name, clip["file_path"], beats, span.length)
        self.recorded = clips.pop("Main")
        save(run / "recorded.json", self.recorded)
        info = excerpt(
            self.recorded["file_path"],
            span,
            run / "audio",
            self.recorded["start_time"],
            time.monotonic() - start,
            "Live",
            verified=lengths["Main"],
        )
        retention.record(self, run, info, previous)
        files = {name: Path(clip["file_path"]) for name, clip in clips.items()}
        return dict(directory=str(run / "audio"), report=info), files, previous
