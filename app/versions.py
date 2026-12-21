"""Two-file audition protocol. Each version lives beside the reserved copy."""

import gzip
import hashlib
import json
from pathlib import Path
import time
import uuid
import anyio
import envelopes as env
import expression
from edits import parameters
from listening import Range, compare, require, save


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def file(b, ticket, suffix):
    return b.folder / (uuid.UUID(ticket).hex + "-" + suffix + ".json")


def candidate(parent, token):
    return parent / ("Automation-" + uuid.UUID(token).hex + ".als")


def candidate_sha(folder, token, stage):
    # Live serializes the staged XML again when saving after the B recording.
    receipt = folder / (uuid.UUID(token).hex + "-resaved.json")
    if not receipt.exists():
        return stage["version_sha"]
    require(receipt.resolve() == receipt, "Linked checkpoint receipt")
    row = load(receipt)
    require(
        stage.get("automatic")
        and row["before"] == stage["version_sha"]
        and row["path"] == stage["version"],
        "Wrong Live save receipt",
    )
    return row["after"]


def recognize(folder, base, current):
    if current == base:
        return base
    require(
        current.parent == base.parent
        and current.stem.startswith("Automation-")
        and folder.resolve() == folder,
        "Wrong live_set.file_path",
    )
    token = uuid.UUID(current.stem.removeprefix("Automation-")).hex
    stage = load(folder / (token + "-stage.json"))
    require(
        current == candidate(base.parent, token)
        and current.resolve() == current
        and current == Path(stage["version"])
        and current.is_file(),
        "Not a reserved version",
    )
    decision = folder / (token + "-decision.json")
    if decision.exists():
        require(load(decision)["decision"] == "keep", "This audition was rejected")
    else:
        require(
            sha(current) == candidate_sha(folder, token, stage),
            "Candidate changed. Inspect before proceeding.",
        )
    return current


def targets(b, track, device):
    digest = sha(b.expected)
    _, root = env.read(b.expected)
    t, d = env.locate(root, track, device)
    info = parameters(b, track, device)
    require(
        t.find("Name/EffectiveName").get("Value") == info["track"]["name"]
        and d.tag == info["device"]["class_name"],
        "Save the working copy first. Track or device mismatch.",
    )
    controls, blocked = [], []
    for p in info["parameters"]:
        try:
            require(p["is_enabled"] and not p["is_quantized"], "Disabled or discrete")
            _, lane, meta = env.lookup(t, d, p["name"], p.get("original_name"))
            require(
                p["automation_state"] == int(meta["automated"]),
                "Live and saved automation differ",
            )
            if lane is not None:
                env.events(lane)
            if "plugin" in meta:
                require(
                    info["device"]["class_display_name"] == meta["plugin"]
                    and sum(x["name"] == p["name"] for x in info["parameters"]) == 1
                    and p["min"] == 0
                    and p["max"] == 1,
                    "Check plug-in identity, name and live range",
                )
                require(
                    meta["low"] <= meta["manual"] <= meta["high"]
                    and abs(meta["manual"] - 0.1234567687) > 1e-9,
                    "Uninitialized plug-in value. Adjust, save and rescan",
                )
                if lane is None and (meta["low"], meta["high"]) == (0, 1):
                    require(
                        abs(meta["manual"] - p["value"]) < 1e-5,
                        "Save or check non-linear plug-in mapping",
                    )
            if "original" in meta:
                require((p["min"], p["max"]) == (0, 127), "Unexpected macro range")
        except RuntimeError as exc:
            blocked.append(dict(index=p["index"], name=p["name"], reason=str(exc)))
            continue
        if lane is not None:
            nodes = lane.find("Automation/Events")
            meta["breakpoints"] = [
                dict(beat=float(n.get("Time")), value=float(n.get("Value")))
                for n in list(nodes)[:256]
            ]
            meta["count"] = len(nodes)
        meta.update(
            index=p["index"],
            enabled=p["is_enabled"],
            automation_state=p["automation_state"],
        )
        controls.append(meta)
    require(sha(b.expected) == digest, "Set changed while reading targets")
    return dict(
        track=info["track"],
        device=info["device"],
        controls=controls,
        blocked=blocked,
        set_sha=digest,
    )


def control(b, spec):
    data = targets(b, spec["track"], spec["device"])
    match = [
        x
        for x in data["controls"]
        if x["index"] == spec["parameter"] and x["name"] == spec["name"]
    ]
    require(
        len(match) == 1
        and match[0]["enabled"] is True
        and match[0]["automation_state"] == int(match[0]["automated"]),
        "Control disabled, overridden or stale",
    )
    p = parameters(b, spec["track"], spec["device"])["parameters"][spec["parameter"]]
    require(
        p["name"] == spec["name"]
        and p["is_enabled"]
        and not p["is_quantized"]
        and p["automation_state"] == match[0]["automation_state"],
        "Live parameter changed",
    )
    return match[0], p


def check_identity(meta, prior):
    require(
        meta["automated"]
        and all(
            meta.get(key) == prior.get(key)
            for key in (
                "target",
                "plugin",
                "plugin_id",
                "format",
                "original",
                "low",
                "high",
            )
        ),
        "Wrong automation lane",
    )


def check_motion(samples, tx):
    start = tx["start"]
    stop = start + tx["edit"]["points"][-1]["time"]
    values = [value for beat, value in samples if start <= beat < stop]
    require(
        len(values) >= 2
        and all(0 <= v <= 1 for v in values)
        and max(values) - min(values) > 1e-6,
        "Plug-in movement unverified. Reopen baseline and revert.",
    )
    if not tx["prior"]["automated"]:
        before = [v for beat, v in samples if beat < start - 0.25]
        require(
            all(abs(v - tx["source_control"]["value"]) < 1e-4 for v in before),
            "Plug-in baseline shifted during pre-roll. Reopen baseline and revert.",
        )


def timing(b, tx):
    """Check actual stored event times after an optional Live Save, not poll times."""
    spec = tx["edit"]
    require(
        b.expected == Path(tx["version"]), "Open the automation version to check timing"
    )
    meta, _ = control(b, spec)
    check_identity(meta, tx["prior"])
    _, root = env.read(b.expected)
    _, lane, _ = env.lookup(
        *env.locate(root, spec["track"], spec["device"]),
        spec["name"],
        spec.get("original"),
    )
    require(lane is not None and meta["automated"], "Missing saved envelope")
    first = tx["start"]
    last = first + spec["points"][-1]["time"]
    actual = [
        n
        for n in env.events(lane)
        if first - 1e-6 <= float(n.get("Time")) <= last + 1e-6
    ]
    require(
        len(actual) == len(spec["points"]),
        "Live changed the breakpoint count. Inspect the saved lane.",
    )
    bpm = b.song()["tempo"]
    errors = []
    for event, requested in zip(actual, spec["points"]):
        beat = float(event.get("Time"))
        value = float(event.get("Value"))
        require(
            abs(value - requested["value"]) <= 1e-5 * max(1, abs(value)),
            "Saved value mismatch",
        )
        errors.append(round((beat - first - requested["time"]) * 60000 / bpm, 6))
    return dict(
        count=len(errors),
        max_error_ms=max(map(abs, errors)),
        errors_ms=errors,
        file_changed_since_staging=sha(b.expected) != tx["version_sha"],
        baseline_hash_matches=sha(Path(tx["base"])) == tx["base_sha"],
    )


async def stage(b, spec, bar, bars, intent, expected_sha, *, automatic=False):
    require(
        intent.strip() and sha(b.expected) == expected_sha,
        "Read current saved automation targets first",
    )
    s = b.song()
    if automatic:
        import live_files

        live_files.clean_window(b.expected)
    span = Range(
        bar, bars, s["tempo"], (s["signature_numerator"], s["signature_denominator"])
    )
    raw, tree = env.read(b.expected)
    midi = spec.get("kind") == "expression"
    if midi:
        meta, p = expression.check(b, tree, spec), None
        updated = expression.patch(raw, tree, spec, span)
    else:
        meta, p = control(b, spec)
        if "original" in meta:
            spec = dict(spec, original=meta["original"])
        updated, _ = env.patch(raw, tree, spec, span)
    token = uuid.uuid4().hex
    version = candidate(b.expected.parent, token)
    state = b.fingerprint()
    a = await b.capture(bar, bars, 1, 0)
    require(
        state == b.fingerprint() and sha(b.expected) == expected_sha,
        "Baseline changed during capture",
    )
    if automatic:
        # A temporary recording can dirty Live. Rebuild B from what Live
        # actually saved, retaining unrelated changes to the serialized XML.
        expected_sha = await live_files.checkpoint(b, expected_sha)
        raw, saved = env.read(b.expected)
        require(
            state == b.fingerprint()
            and sha(b.expected) == expected_sha
            and env.lane_hash(saved) == env.lane_hash(tree),
            "Baseline changed on save. Read targets again.",
        )
        if midi:
            require(
                expression.check(b, saved, spec) == meta
                and expression.curves(saved, spec["track"], spec["clip"])
                == expression.curves(tree, spec["track"], spec["clip"]),
                "Saved MIDI or expression changed",
            )
            updated = expression.patch(raw, saved, spec, span)
        else:
            require(control(b, spec)[0] == meta, "Saved control changed")
            updated, _ = env.patch(raw, saved, spec, span)
    with version.open("xb") as f:
        f.write(gzip.compress(updated, mtime=0))
    require(env.read(version)[0] == updated, "Version write mismatch")
    tx = dict(
        ticket=token,
        automatic=automatic,
        base=str(b.expected),
        base_sha=expected_sha,
        lanes=env.lane_hash(tree),
        version=str(version),
        version_sha=sha(version),
        edit=spec,
        prior=meta,
        a=a,
        bar=bar,
        bars=bars,
        intent=intent,
        start=span.start,
        source_control=p,
    )
    save(file(b, token, "stage"), tx)
    return dict(
        ticket=token,
        open_in_live=str(version),
        baseline=str(b.expected),
        a=a,
        next_step="Open this version in Live. Preserve any unrelated unsaved work. Then call "
        + ("compare_expression" if midi else "compare_device_automation"),
    )


def verify_curve(root, spec):
    lanes = [
        row
        for row in expression.curves(root, spec["track"], spec["clip"])
        if row["dimension"] == spec["dimension"]
        and row.get("note_id") == spec.get("note_id")
    ]
    require(
        len(lanes) == 1 and lanes[0]["count"] == len(spec["points"]),
        "Missing or changed saved expression",
    )
    scale = {"bend": 8192, "pitch": 8192 / 48}.get(spec["dimension"], 127)
    for actual, requested in zip(lanes[0]["points"], spec["points"], strict=True):
        expected = min(8191, requested["value"] * scale) / scale
        require(
            abs(actual["time"] - requested["time"]) <= 1e-6
            and abs(actual["value"] - expected) <= 1e-5,
            "Saved expression point changed",
        )


async def audition(b, ticket, midi=False):
    tx = load(file(b, ticket, "stage"))
    before_sha = sha(b.expected)
    require(
        b.expected == Path(tx["version"])
        and before_sha == tx["version_sha"]
        and sha(Path(tx["base"])) == tx["base_sha"]
        and not file(b, ticket, "pair").exists()
        and not file(b, ticket, "resaved").exists(),
        "Need an untested staged version. Check pending tickets and roll back an interrupted comparison.",
    )
    spec = tx["edit"]
    if tx.get("automatic"):
        import live_files

        live_files.clean_window(b.expected)
    require(
        midi == (spec.get("kind") == "expression"), "Use the matching comparison tool"
    )
    if midi:
        meta = expression.check(b, env.read(b.expected)[1], spec)
        require(meta["notes"] == tx["prior"]["notes"], "MIDI changed on reload")
    else:
        meta, p = control(b, spec)
        check_identity(meta, tx["prior"])
    state = b.fingerprint()
    samples = []
    b.observe_lane = None if midi else (p["$id"], samples)
    try:
        take = await b.capture(tx["bar"], tx["bars"], 1, 0)
    finally:
        b.observe_lane = None
    require(
        state == b.fingerprint() and sha(b.expected) == before_sha,
        "Version changed",
    )
    if tx.get("automatic"):
        # A cancelled MCP call must not strand a changed version between the
        # native Save and its receipt. No other operation may use the socket.
        with anyio.CancelScope(shield=True):
            after_sha = await live_files.checkpoint(b, before_sha)
            if after_sha != before_sha:
                save(
                    file(b, ticket, "resaved"),
                    dict(before=before_sha, after=after_sha, path=str(b.expected)),
                )
        require(
            state == b.fingerprint()
            and sha(b.expected) == after_sha
            and sha(Path(tx["base"])) == tx["base_sha"],
            "Version changed on save",
        )
        if midi:
            root = env.read(b.expected)[1]
            require(expression.check(b, root, spec) == meta, "Saved MIDI changed")
            verify_curve(root, spec)
    require(
        midi
        or (
            len(samples) >= 2 and all(x[0] < y[0] for x, y in zip(samples, samples[1:]))
        ),
        "Playback unverified",
    )
    if "plugin" in meta:
        check_motion(samples, tx)
    pair = dict(
        ticket=tx["ticket"],
        edit=spec,
        bar=tx["bar"],
        bars=tx["bars"],
        intent=tx["intent"],
        stored_timing=None if midi else timing(b, tx),
        base=tx["base"],
        version=tx["version"],
        a=tx["a"],
        b=take,
        playback=samples,
        state=state,
        comparison=compare(
            Path(tx["a"]["directory"]), Path(take["directory"]), matched=True
        ),
        ready=time.time(),
        next_step="Hear A and B, then decide. Revert/refine reopens the baseline."
        if tx.get("automatic")
        else "Hear A and B. Keep here or reopen the baseline before revert/refine.",
    )
    save(file(b, ticket, "pair"), pair)
    return pair


def finish(b, ticket, choice, heard, confidence):
    tx = load(file(b, ticket, "stage"))
    dest = file(b, ticket, "decision")
    require(
        not dest.exists() and choice in ("keep", "refine", "revert") and heard.strip(),
        "Invalid decision",
    )
    pairfile = file(b, ticket, "pair")
    pair = load(pairfile) if pairfile.exists() else None
    require(sha(Path(tx["base"])) == tx["base_sha"], "Original checkpoint changed")
    if choice == "keep":
        require(
            pair
            and b.expected == Path(tx["version"])
            and sha(b.expected) == candidate_sha(b.folder, ticket, tx)
            and b.fingerprint() == pair["state"],
            "Recheck the comparison before keeping",
        )
        if tx["edit"].get("kind") == "expression":
            expression.check(b, env.read(b.expected)[1], tx["edit"])
        else:
            control(b, tx["edit"])
        rollback = None
    else:
        if b.expected != Path(tx["base"]):
            return dict(
                complete=False,
                open_in_live=tx["base"],
                next_step="Reopen baseline and retry the same decision to verify rollback",
            )
        midi = tx["edit"].get("kind") == "expression"
        if midi:
            meta = expression.check(b, env.read(b.expected)[1], tx["edit"])
        else:
            meta, p = control(b, tx["edit"])
        require(
            env.lane_hash(env.read(b.expected)[1]) == tx["lanes"]
            and meta == tx["prior"]
            and (midi or abs(tx["source_control"]["value"] - p["value"]) < 1e-5),
            "Baseline envelopes or playback value changed",
        )
        rollback = dict(
            verified=True, all_saved_envelopes=True, baseline_sha=tx["base_sha"]
        )
    result = dict(
        complete=True,
        decision=choice,
        heard=heard,
        confidence=confidence,
        rollback=rollback,
    )
    if pair:
        sent = [
            load(f)["sent"]
            for k in ("a", "b")
            for f in Path(pair[k]["directory"]).glob("delivery-*.json")
        ]
        result["last_audio_to_decision_s"] = (
            round(time.time() - max(sent), 3) if sent else None
        )
    save(dest, dict(pair=pair, **result))
    return result
