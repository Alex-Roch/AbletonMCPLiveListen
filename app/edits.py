"""One new musical idea per ticket. No arbitrary Live calls are exposed."""

import math
import time
import uuid
from pathlib import Path

import anyio
import audio_clips
import samplers
import note_edits
import plugins
import efficient
import presets
import json
import automation
from MCP_Server import extended_tools as upstream
from bridge import check_copy, CLIP
from listening import compare, require, Range, save

INSTRUMENTS = (
    "Operator",
    "Drift",
    "Analog",
    "Electric",
    "Meld",
    "Wavetable",
    "Tension",
    "Collision",
)
EFFECTS = (
    "Reverb",
    "Delay",
    "Echo",
    "Auto Filter",
    "Chorus-Ensemble",
    "Multiband Dynamics",
    "Utility",
    "EQ Eight",
    "Saturator",
    "Compressor",
    "Drum Buss",
    "Phaser-Flanger",
)
PARAMS = (
    "name original_name min max value is_enabled automation_state is_quantized $display"
)


def ref(obj):
    return "id " + str(obj["$id"])


def at(rows, index):
    require(0 <= index < len(rows), "Index out of bounds")
    return rows[index]


def parameters(b, track, device):
    require(track >= 0 and device >= 0, "Use nonnegative track and device indices")
    owner = f"live_set tracks {track}"
    path = f"{owner} devices {device}"
    t, d, rows = b.read_many(
        [
            (owner, "name"),
            (path, "name class_name class_display_name"),
            (path + " parameters", PARAMS),
        ]
    )
    return dict(
        track=t, device=d, parameters=[dict(index=i, **p) for i, p in enumerate(rows)]
    )


NAMES = "C C# D D# E F F# G G# A A# B".split()


def pitch(p):
    return f"{NAMES[p % 12]}{p // 12 - 2} ({p})"


def phrase(notes, length):
    """Check a clip's notes and name every clash, so one retry is enough."""
    require(1 <= len(notes) <= 256, "Write 1 to 256 notes per phrase")
    held, wrong = {}, []
    for n in sorted(notes, key=lambda n: n["start_time"]):
        p, v, t, d = (n[k] for k in ("pitch", "velocity", "start_time", "duration"))
        require(
            set(n) == {"pitch", "velocity", "start_time", "duration"}
            and type(p) is int
            and type(v) is int
            and 0 <= p <= 127
            and 1 <= v <= 127
            and t >= 0
            and d >= 1 / 960,
            "Invalid note. Use pitch 0-127, velocity 1-127, start 0 or later and a positive duration",
        )
        began, end = held.get(p, (0, 0))
        if t < end:
            wrong.append(
                f"{pitch(p)} at beat {t:g} starts before the one at {began:g} ends ({end:g})"
            )
        if t + d > length:
            wrong.append(
                f"{pitch(p)} at beat {t:g} ends at {t + d:g}, past the clip's {length:g}"
            )
        if t + d > end:
            held[p] = (t, t + d)
    more = f" and {len(wrong) - 6} more" if len(wrong) > 6 else ""
    require(
        not wrong,
        "Overlapping or out-of-clip notes. Beats count from 0. "
        + "; ".join(wrong[:6])
        + more,
    )


def prepare(b, spec, span):
    kind = spec["kind"]
    rows = b.get("live_set tracks", "name has_midi_input has_audio_output")
    if kind == "sampler":
        return samplers.prepare(b, spec)
    if kind == "audio":
        spec["track"] = len(rows)
        return dict(tracks=[r["$id"] for r in rows], **audio_clips.plan(spec, span))
    if kind == "audio_edit":
        return audio_clips.edit_plan(b, spec, span)
    if kind in ("instrument", "midi"):
        require(0 < len(spec["name"].strip()) <= 64, "Give the phrase a short name")
        phrase(spec["notes"], span.measure * span.bars)
        spec.update(start=span.start, length=span.measure * span.bars)
    if kind == "instrument":
        spec["track"] = spec.get("at", len(rows))
        if "voices" in spec:
            return dict(
                tracks=[r["$id"] for r in rows],
                files=samplers.plan(
                    spec["voices"], spec["notes"], spec["instrument"] == "Drum Rack"
                ),
            )
        require(
            "plugin" in spec or "preset" in spec or spec["instrument"] in INSTRUMENTS,
            "Unsupported stock instrument",
        )
        return dict(tracks=[r["$id"] for r in rows])
    t = at(rows, spec["track"])
    require(t["has_audio_output"] is True, "Choose a track with audio output")
    if kind == "notes":
        require(spec["clip"] >= 0 and t["has_midi_input"] is True, "Choose a MIDI clip")
        before = b.notes(spec["track"], spec["clip"])
        note_edits.plan(before, spec["changes"], span)
        return before
    if kind == "midi":
        require(t["has_midi_input"] is True, "Need a MIDI track")
        clips = b.get(ref(t) + " arrangement_clips", CLIP)
        require(
            all(
                c["end_time"] <= span.start
                or c["start_time"] >= span.start + spec["length"]
                for c in clips
            ),
            "Occupied Arrangement range",
        )
        return dict(track=t, clips=clips)
    if kind == "automation":
        automation.validate(spec, span)
        automation.unarmed(b)
        spec["effect"] = "Utility"
    if kind in ("effect", "automation"):
        require(
            "plugin" in spec or spec["effect"] in EFFECTS,
            "Unsupported stock audio effect",
        )
        return dict(track=t, devices=b.get(ref(t) + " devices", "name class_name"))
    require(kind == "parameter", "Unknown edit")
    info = parameters(b, spec["track"], spec["device"])
    p = at(info["parameters"], spec["parameter"])
    v = spec["value"]
    usable(p, v, spec["name"])
    require(
        spec.get("batched") or abs(p["value"] - v) > 1e-6,
        f"{p['name']} is already {p.get('$display') or v}",
    )
    return dict(track=t, device=info["device"], parameter=p)


def identify(p, name):
    require(
        p["name"] == name,
        f"Index {p.get('index')} is '{p['name']}', not '{name}'. Read device_parameters again",
    )


def usable(p, v, name):
    """Say which check a control failed, with what would have worked."""
    identify(p, name)
    require(p["is_enabled"] is True, f"{name} is disabled in the device's current mode")
    require(
        p["automation_state"] == 0,
        f"{name} is automated. Use automation_targets instead of a static value",
    )
    require(
        math.isfinite(v) and p["min"] <= v <= p["max"],
        f"{name} takes raw {p['min']:g} to {p['max']:g}, got {v:g}",
    )
    require(
        not p.get("is_quantized") or int(v) == v,
        f"{name} is stepped. Use a whole number",
    )


def named(rows, name, label="control"):
    """One row by exact name, ignoring case, or an error listing near matches."""
    hits = [i for i, r in enumerate(rows) if r["name"].casefold() == name.casefold()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        require(False, f"{label} '{name}' is ambiguous. Use an index: {hits}")
    import difflib

    names = [r["name"] for r in rows]
    folded = {n.casefold(): n for n in names}
    close = [
        folded[n] for n in difflib.get_close_matches(name.casefold(), folded, 5, 0.4)
    ]
    require(
        False, f"No {label} named '{name}'. Closest: {', '.join(close or names[:8])}"
    )


def set_value(b, path, value, prop="value"):
    b.send_command("lom_set", dict(path=path, property=prop, value=value))


def focus_plugin(b, info):
    require(info["device"]["class_name"] == "PluginDevice", "Choose a plug-in instance")
    set_value(b, "live_set view", upstream.ref(ref(info["track"])), "selected_track")
    call(b, "live_set view", "select_device", upstream.ref(ref(info["device"])))
    require(
        b.get("live_set view", "selected_track")["selected_track"]["$id"]
        == info["track"]["$id"],
        "Live selection changed",
    )


def call(b, path, method, *args):
    return b.send_command("lom_call", dict(path=path, method=method, args=list(args)))


def apply(b, tx):
    spec, old = tx["spec"], tx["before"]
    kind = spec["kind"]
    if kind == "notes":
        return note_edits.write(b, tx)
    if kind == "parameter":
        p = old["parameter"]
        set_value(b, ref(p), spec["value"])
        tx["owned"] = p["$id"]
        return
    with upstream.playhead_put_back(), upstream.arms_put_back():
        if kind == "sampler":
            return samplers.edit(b, tx)
        if kind == "audio_edit":
            return audio_clips.change(b, tx)
        if kind in ("instrument", "audio"):
            steps = [
                upstream.op_call(
                    "live_set",
                    "create_audio_track" if kind == "audio" else "create_midi_track",
                    spec.get("at", -1),
                ),
                dict(
                    type="lom_get",
                    params=dict(path="live_set tracks", properties=["name"]),
                ),
            ]
            results = b.send_command("batch", dict(commands=steps, stop_on_error=True))[
                "results"
            ]
            require(
                len(results) == 2
                and all(row["status"] == "success" for row in results),
                "New track could not be verified",
            )
            rows = results[1]["result"]["items"]
            place = spec.get("at", len(old["tracks"]))
            require(
                results[1]["result"]["length"] == len(rows) == len(old["tracks"]) + 1
                and [r["$id"] for r in rows if r is not rows[place]] == old["tracks"]
                and rows[place]["$id"] not in old["tracks"],
                "Track list changed",
            )
            t = rows[place]
            tx["owned"] = t["$id"]
            set_value(b, ref(t), spec["name"], "name")
            set_value(b, ref(t) + " mixer_device volume", 0.62)
            if kind == "audio":
                return audio_clips.arrange(b, tx, t)
            if "plugin" in spec or "preset" in spec:
                return
            tx["instrument"] = upstream.insert_devices(ref(t), [[spec["instrument"]]])[
                0
            ][0]
            if "voices" in spec:
                samplers.create(b, tx)
        else:
            t = old["track"]
        if kind in ("effect", "automation"):
            if "plugin" in spec:
                return
            tx["owned"] = upstream.insert_devices(ref(t), [[spec["effect"]]])[0][0]
            if "source" in spec:
                try:
                    key_from(b, tx["owned"], spec["source"], spec["tap"])
                except Exception:
                    # Nothing else refers to this device yet, so a wrong name
                    # must not leave it behind.
                    devices = b.get(ref(t) + " devices", "name")
                    if devices and devices[-1]["$id"] == tx["owned"]:
                        call(b, ref(t), "delete_device", len(devices) - 1)
                    raise
            return
        write_phrase(b, tx, t)


def pick(b, device, what, wanted, fits):
    """Set one routing choice of a device by the name Live shows."""
    field = f"available_input_routing_{what}s"
    options = b.get(f"id {device}", field)[field]
    names = [o["display_name"] for o in options]
    hits = [i for i, name in enumerate(names) if fits(name)]
    require(
        len(hits) == 1,
        f"{'No' if not hits else 'More than one'} sidechain {what} fits '{wanted}'. "
        f"Live offers: {', '.join(names)}",
    )
    set_value(
        b,
        f"id {device}",
        upstream.ref(f"id {device} {field} {hits[0]}"),
        f"input_routing_{what}",
    )


def key_from(b, device, source, tap):
    """Let a new Compressor duck from a track, or from one pad of its Drum Rack."""
    name = at(b.get("live_set tracks", "name"), source)["name"]
    pick(b, device, "type", name, lambda shown: shown == name)
    short = tap.casefold()
    pick(
        b,
        device,
        "channel",
        tap,
        lambda shown: (
            shown.casefold() == short
            or shown.casefold().endswith(f"| {short} | post fx")
        ),
    )
    switch = named(b.get(f"id {device} parameters", "name"), "S/C On")
    set_value(b, ref(b.get(f"id {device} parameters {switch}", "name")), 1.0)


def keyed(b, device):
    kind, channel = (
        b.get(f"id {device}", f"input_routing_{k}")[f"input_routing_{k}"][
            "display_name"
        ]
        for k in ("type", "channel")
    )
    switch = named(b.get(f"id {device} parameters", "name"), "S/C On")
    on = b.get(f"id {device} parameters {switch}", "value")["value"]
    require(on == 1, "The sidechain did not switch on")
    return f"{kind} | {channel}"


def write_phrase(b, tx, t):
    spec = tx["spec"]
    clip = call(b, ref(t), "create_midi_clip", spec["start"], spec["length"])["result"]
    tx["clip"] = clip["$id"]
    tx.setdefault("owned", tx["clip"])
    set_value(b, ref(clip), spec["name"], "name")
    b.send_command(
        "clip_write_notes",
        dict(clip_path=ref(clip), mode="add", notes=spec["notes"]),
    )


def readback(b, tx):
    spec = tx["spec"]
    i, kind = spec["track"], spec["kind"]
    if kind == "sampler":
        return samplers.read_edit(b, tx)
    if kind == "audio_edit":
        return audio_clips.edit_readback(b, tx)
    if kind == "notes":
        current = note_edits.read(b, tx)
        require(note_edits.equivalent(current, tx["planned"]), "MIDI readback changed")
        return current
    t = at(b.get("live_set tracks", "name"), i)
    require(
        t["$id"]
        == (
            tx["owned"]
            if kind in ("instrument", "audio")
            else tx["before"]["track"]["$id"]
        ),
        "Track changed",
    )
    if kind == "audio":
        return audio_clips.sequence_readback(b, tx, t)
    if kind == "parameter":
        info = parameters(b, i, spec["device"])
        p = at(info["parameters"], spec["parameter"])
        require(
            p["$id"] == tx["owned"]
            and p["automation_state"] == 0
            and abs(p["value"] - spec["value"]) < 1e-5,
            "Parameter readback failed",
        )
        return p
    if kind in ("effect", "automation"):
        devices = b.get(ref(t) + " devices", "name class_name")
        require(
            devices[:-1] == tx["before"]["devices"]
            and devices[-1]["$id"] == tx["owned"]
            and devices[-1]["name"] == spec["effect"],
            "Effect readback failed",
        )
        if kind == "automation":
            p = b.get(ref(tx["lane"]), "name automation_state")
            require(
                p["name"] == spec["name"] and p["automation_state"] == 1,
                "Automation is missing or overridden",
            )
            return dict(device=devices[-1], index=len(devices) - 1, lane=p)
        if "source" in spec:
            return dict(
                device=devices[-1],
                index=len(devices) - 1,
                sidechain=keyed(b, tx["owned"]),
            )
        return dict(device=devices[-1], index=len(devices) - 1)
    if kind == "instrument":
        if "group" in spec:
            parent = b.get(ref(t), "group_track")["group_track"] or {}
            require(parent.get("$id") == spec["group"], "The track missed its group")
        devices = b.get(ref(t) + " devices", "name class_name")
        require(
            len(devices) == 1
            and devices[0]["$id"] == tx["instrument"]
            and devices[0]["name"]
            == (
                spec["name"] if spec["instrument"] == "Simpler" else spec["instrument"]
            ),
            "Instrument readback failed",
        )
        if "voices" in spec:
            samplers.read_new(b, tx)
        if "synth" in tx:
            require(
                presets.serum_rack.verify(b, devices[0], spec["preset"]) == tx["synth"],
                "Serum instance changed",
            )
    clips = b.get(ref(t) + " arrangement_clips", CLIP)
    other = [c for c in clips if c["$id"] != tx["clip"]]
    require(other == tx["before"].get("clips", []), "Existing clips changed")
    (j,) = [j for j, c in enumerate(clips) if c["$id"] == tx["clip"]]
    info = b.notes(i, j)
    c = info["clip"]
    require(
        c["name"] == spec["name"]
        and c["start_time"] == spec["start"]
        and c["end_time"] == spec["start"] + spec["length"],
        "Placement mismatch",
    )

    def signature(notes):
        return sorted(
            (
                n["pitch"],
                round(n["start_time"], 4),
                round(n["duration"], 4),
                n["velocity"],
                n.get("mute", False),
            )
            for n in notes
        )

    require(
        signature(info["notes"]) == signature(spec["notes"]), "MIDI readback failed"
    )
    return info


def restore(b, tx):
    if tx["spec"]["kind"] == "batch":
        import composition

        return composition.restore(b, tx)
    check_copy(b.song(), b.expected)
    require(
        b.song()["$id"] == tx["song"] and str(b.expected) == tx["set"], "Different Set"
    )
    spec, old = tx["spec"], tx["before"]
    kind = spec["kind"]
    if "state" in tx:
        require(
            b.fingerprint(expected_view=tx["view"]) == tx["state"],
            "Changed since audition. Inspect before rollback.",
        )
    if "after" in tx:
        # Batch steps carry no scan of their own. The batch checks the whole
        # Set first and last, and each inverse checks its own object here.
        require(
            readback(b, tx) == tx["after"],
            "Changed since audition. Inspect before rollback.",
        )
    if kind == "notes":
        note_edits.write(b, tx, inverse=True)
    elif kind == "parameter":
        p = old["parameter"]
        now = b.get(ref(p), "value automation_state")
        require(
            now["automation_state"] == 0 and abs(now["value"] - spec["value"]) < 1e-5,
            "Parameter changed",
        )
        set_value(b, ref(p), p["value"])
    else:
        with upstream.playhead_put_back(), upstream.arms_put_back():
            if kind == "sampler":
                samplers.restore(b, tx)
            elif kind == "audio_edit":
                audio_clips.change(b, tx, inverse=True)
            elif kind in ("instrument", "audio"):
                rows = b.get("live_set tracks", "name")
                require(
                    at(rows, spec["track"])["$id"] == tx["owned"]
                    and [t["$id"] for t in rows if t["$id"] != tx["owned"]]
                    == old["tracks"],
                    "Track changed",
                )
                mine = rows[spec["track"]]
                require(
                    not any(
                        s["has_clip"]
                        for s in b.get(ref(mine) + " clip_slots", "has_clip")
                    ),
                    "New Session material found",
                )
                if kind == "audio":
                    require(
                        not b.get(ref(mine) + " devices", "name")
                        and [
                            c["$id"]
                            for c in b.get(ref(mine) + " arrangement_clips", "name")
                        ]
                        == tx.get("audio_ids", []),
                        "New material on the audio track. Inspect before removal.",
                    )
                call(b, "live_set", "delete_track", spec["track"])
            elif kind == "midi":
                call(
                    b,
                    ref(old["track"]),
                    "delete_clip",
                    upstream.ref("id " + str(tx["owned"])),
                )
            elif kind in ("effect", "automation"):
                devices = b.get(ref(old["track"]) + " devices", "name class_name")
                require(
                    devices[:-1] == old["devices"]
                    and devices[-1]["$id"] == tx["owned"],
                    "Device changed",
                )
                call(b, ref(old["track"]), "delete_device", len(devices) - 1)
    if not tx.get("batch_step"):
        return verify_inverse(b, tx)


def verify_inverse(b, tx):
    # Live clears Detail View when deleting an unrelated temporary track.
    require(
        b.fingerprint(expected_view=tx["view"]) == tx["initial"],
        "Check restored state in the copy",
    )
    current = b.state()
    view = tx.get("live_view", tx["view"])
    if current["view"] != view:
        current["view"] = view
        b.verify_restore(current, strict=False)
        require(
            b.fingerprint(expected_view=tx["view"]) == tx["initial"],
            "Check restored state in the copy",
        )
    return dict(restored=tx["spec"]["kind"], verified=True)


def resolve(b, tx, choice):
    if tx["spec"]["kind"] == "batch":
        import composition

        return composition.resolve(b, tx, choice)
    check_copy(b.song(), b.expected)
    # Retry verification if Live already removed the owned track before a
    # selection restoration failed. Never issue another delete in this case.
    if (
        choice != "keep"
        and tx["spec"]["kind"] in ("instrument", "audio")
        and str(b.expected) == tx["set"]
        and b.song()["$id"] == tx["song"]
        and [t["$id"] for t in b.get("live_set tracks", "name")]
        == tx["before"]["tracks"]
    ):
        return verify_inverse(b, tx)
    require(
        str(b.expected) == tx["set"]
        and b.song()["$id"] == tx["song"]
        and b.fingerprint() == tx["state"]
        and readback(b, tx) == tx["after"],
        "Set changed since audition. Inspect the copy.",
    )
    if choice != "keep":
        return restore(b, tx)


async def serum_reference(b, target, bar, bars, ticket):
    """Render A on an owned track. Remove it before B, even on cancellation."""
    entry = target["spec"]["reference"]
    rack = await presets.serum_rack.prepare(
        b, presets.serum_path(entry["key"], b.expected.parent), entry
    )
    spec = dict(target["spec"], preset=rack, instrument=entry["name"])
    del spec["reference"]
    tx = dict(target, spec=spec)
    check_copy(b.song(), b.expected)
    require(b.fingerprint() == tx["initial"], "Set changed before Serum comparison")
    b.mix_cache = b.candidate = None
    try:
        apply(b, tx)
        with upstream.playhead_put_back(), upstream.arms_put_back():
            track = await presets.load_live(b, tx)
            write_phrase(b, tx, track)
        tx["after"] = readback(b, tx)
        tx["state"] = b.fingerprint(expected_view=tx["view"])
        save(b.folder / (ticket + "-reference.json"), tx)
        return await b.capture(bar, bars, 1, 0, restore_view=tx["view"])
    finally:
        if "owned" in tx:
            with anyio.CancelScope(shield=True):
                restore(b, tx)


async def audition_edit(b, spec, bar, bars, intent):
    s = b.song()
    check_copy(s, b.expected)
    require(intent.strip(), "Describe the musical intent")
    span = Range(
        bar, bars, s["tempo"], (s["signature_numerator"], s["signature_denominator"])
    )
    ticket = uuid.uuid4().hex
    tx = dict(
        spec=spec,
        song=s["$id"],
        set=str(b.expected),
        initial=b.fingerprint(),
        view=b.state()["view"],
        before=prepare(b, spec, span),
    )
    if spec["kind"] == "notes":
        tx["planned"] = note_edits.plan(tx["before"], spec["changes"], span)
    if spec.get("preset", {}).get("source") == "serum" and "plugin" not in spec:
        entry = spec["preset"]
        spec["preset"] = await presets.serum_rack.prepare(
            b, presets.serum_path(entry["key"], b.expected.parent), entry
        )
    if "reference" in spec:
        a = await serum_reference(b, tx, bar, bars, ticket)
    else:
        a = await efficient.baseline(b, bar, bars, 1, 0, tx["initial"])
    require(
        b.fingerprint() == tx["initial"] and prepare(b, spec, span) == tx["before"],
        "Baseline changed",
    )
    save(b.folder / (ticket + "-plan.json"), tx)
    try:
        apply(b, tx)
        if "plugin" in spec or "preset" in spec:
            with upstream.playhead_put_back(), upstream.arms_put_back():
                track = (
                    await plugins.load(b, tx)
                    if "plugin" in spec
                    else await presets.load_live(b, tx)
                )
                if spec["kind"] == "instrument":
                    write_phrase(b, tx, track)
            if spec["configure"]:
                tx["after"] = readback(b, tx)
                pos = 0 if spec["kind"] == "instrument" else tx["after"]["index"]
                original = parameters(b, spec["track"], pos)
                focus_plugin(b, original)
                tx.update(
                    device=pos,
                    original=original,
                    ticket=ticket,
                    a=a,
                    bar=bar,
                    bars=bars,
                    intent=intent,
                    scope=b.fingerprint(
                        expected_view=tx["view"], configuring=original["device"]["$id"]
                    ),
                )
                save(b.folder / (ticket + "-configure.json"), tx)
                if "preset" in spec:
                    return dict(
                        ticket=ticket,
                        track=spec["track"],
                        device=pos,
                        file=str(presets.serum_path(spec["preset"]["key"])),
                        next_step="Use the preset dropdown on the new Serum 2 instance. Follow the folders under Presets to this exact patch. Verify the displayed title and call complete_preset or rollback. Do not save yet.",
                    )
                return dict(
                    ticket=ticket,
                    track=spec["track"],
                    device=pos,
                    before=original,
                    next_step="Use computer-use in Device View. Expand the selected plug-in’s triangle, enable Configure, adjust one hidden control in the editor, exit Configure, inspect device_parameters then complete_plugin. Do not save yet.",
                )
        automated = spec["kind"] == "automation"
        if automated:
            await automation.record(b, tx)
        return await finish_pair(b, tx, ticket, a, bar, bars, intent)
    except BaseException:
        if "owned" in tx:
            with anyio.CancelScope(shield=True):
                save(b.folder / (ticket + "-interrupted.json"), tx)
                restore(b, tx)
        raise


async def complete(b, ticket, expected, abort=False, preset=False):
    ticket = uuid.UUID(ticket).hex
    path = b.folder / (ticket + "-configure.json")
    require(
        path.exists()
        and not (b.folder / (ticket + "-decision.json")).exists()
        and not (b.folder / (ticket + "-pair.json")).exists(),
        "No open Configure step",
    )
    tx = json.loads(path.read_text(encoding="utf8"))
    check_copy(b.song(), b.expected)
    require(
        tx["set"] == str(b.expected)
        and tx["song"] == b.song()["$id"]
        and readback(b, tx) == tx["after"]
        and tx["scope"]
        == b.fingerprint(
            expected_view=tx["view"], configuring=tx["original"]["device"]["$id"]
        ),
        "Set or chain changed during Configure",
    )
    if abort:
        state = b.state()
        state["view"] = tx["view"]
        b.verify_restore(state, strict=False)
        result = dict(decision="revert", rollback=restore(b, tx))
        save(b.folder / (ticket + "-decision.json"), result)
        return result
    require(preset == ("preset" in tx["spec"]), "Use the correct completion tool")
    if preset:
        presets.verify_selection(tx["spec"]["preset"], expected)
        tx["spec"]["observed_title"] = expected
        return await finish_pair(
            b, tx, ticket, tx["a"], tx["bar"], tx["bars"], tx["intent"]
        )
    now = parameters(b, tx["spec"]["track"], tx["device"])
    added = plugins.additions(tx["original"], now)
    require(
        expected
        and len(added) == 1
        and sum(
            p["name"] == expected and p["is_enabled"] and p["automation_state"] == 0
            for p in added
        )
        == 1,
        "Expected one newly exposed control. Inspect device_parameters or rollback.",
    )
    tx["spec"]["exposed"] = added
    return await finish_pair(
        b, tx, ticket, tx["a"], tx["bar"], tx["bars"], tx["intent"]
    )


async def finish_pair(b, tx, ticket, a, bar, bars, intent):
    spec = tx["spec"]
    automated = spec["kind"] == "automation"
    tx["after"] = readback(b, tx)
    tx["state"] = b.fingerprint(expected_view=tx["view"])
    checkpoint = b.folder / (ticket + ".json")
    if checkpoint.exists() and ("exposed" in spec or "preset" in spec):
        require(
            json.loads(checkpoint.read_text(encoding="utf8")) == tx,
            "Retry changed. Roll back before another trial.",
        )
    else:
        save(checkpoint, tx)
    if automated:
        tx["playback"] = []
        b.observe_lane = (tx["lane"]["$id"], tx["playback"])
    try:
        take = await b.capture(bar, bars, 1, 0, restore_view=tx["view"])
    finally:
        b.observe_lane = None
    if automated:
        automation.verify_playback(tx)
    resolve(b, tx, "keep")
    comparison = compare(Path(a["directory"]), Path(take["directory"]), matched=True)
    pair = dict(
        ticket=ticket,
        intent=intent,
        bar=bar,
        bars=bars,
        edit=spec,
        object_id=tx["owned"],
        a=a,
        b=take,
        comparison=comparison,
        ready=time.time(),
    )
    if automated:
        pair["automation"] = {
            k: tx[k] for k in ("recorded", "write_seconds", "playback")
        }
    if spec["kind"] in ("audio", "audio_edit"):
        pair["audio_track"] = spec["track"]
    if "voices" in spec or spec["kind"] == "sampler":
        pair["sampler_track"] = spec["track"]
    efficient.offer(b, pair, tx["state"])
    save(b.folder / (ticket + "-pair.json"), pair)
    return pair
