"""Compare one note mute in context. Roll back automatically on a failed audition."""

import time
import efficient
import uuid
from pathlib import Path
import anyio
from listening import compare, save, require, digest


async def audition(b, track, clip, note_id, bar, bars, intent, pre=1, tail=0):
    session = b.folder / uuid.uuid4().hex
    session.mkdir()
    whole = note_id is None
    before = b.notes(track, clip, whole)
    target = (before["clip"]["$id"], note_id)
    reuse = efficient.reuse_enabled.get()
    if reuse:
        stamp, full = b.fingerprint(target, include_full=True)
    else:
        stamp, full = b.fingerprint(target), None
    baseline = await efficient.baseline(b, bar, bars, pre, tail, full)
    require(
        b.notes(track, clip, whole) == before and b.fingerprint(target) == stamp,
        "Baseline invalidated by a Set change",
    )
    save(
        session / "baseline.json",
        dict(source=digest(before), state=stamp, audio=baseline),
    )
    ticket = b.change(track, clip, note_id, True)
    try:
        take = await b.capture(bar, bars, pre, tail)
        if reuse:
            after, full = b.fingerprint(target, include_full=True)
        else:
            after = b.fingerprint(target)
        require(
            after == stamp,
            "Other changes detected. Discarding comparison.",
        )
        paths = [Path(r["directory"]) for r in (baseline, take)]
        comparison = compare(*paths, matched=True)
        result = dict(
            ticket=ticket,
            state=stamp,
            intent=intent,
            bar=bar,
            bars=bars,
            edit=dict(track=track, clip=clip, note_id=note_id, mute=True),
            a=baseline,
            b=take,
            comparison=comparison,
            ready=time.time(),
        )
        efficient.offer(b, result, full)
        save(b.folder / (ticket + "-pair.json"), result)
        return result
    except BaseException:
        with anyio.CancelScope(shield=True):
            b.revert(ticket)
        raise


def decide(b, ticket, decision, heard, confidence):
    import json

    submitted = time.time()
    token = uuid.UUID(ticket).hex
    pair = json.loads((b.folder / (token + "-pair.json")).read_text())
    tx = json.loads((b.folder / (token + ".json")).read_text())
    dest = b.folder / (token + "-decision.json")
    require(
        not dest.exists()
        and decision in ("keep", "refine", "revert")
        and heard.strip(),
        "Provide a new listening decision",
    )
    if "spec" in tx:
        from edits import resolve

        rollback = resolve(b, tx, decision)
    else:
        from bridge import check_copy

        s = b.song()
        check_copy(s, b.expected)
        require(
            s["$id"] == tx["song"]
            and b.notes(tx["track"], tx["clip"], tx["note_id"] is None) == tx["after"],
            "Clip or Set changed. Inspect before deciding.",
        )
        if decision == "keep":
            require(
                b.fingerprint((tx["before"]["clip"]["$id"], tx["note_id"]))
                == pair["state"],
                "Set changed since the pair. Revert or audition again.",
            )
        rollback = None if decision == "keep" else b.revert(token)
    emissions = [
        sent
        for k in ("a", "b")
        for p in Path(pair[k]["directory"]).glob("delivery-*.json")
        if (sent := json.loads(p.read_text())["sent"]) >= pair["ready"]
    ]
    result = dict(
        decision=decision,
        heard=heard,
        confidence=confidence,
        rollback=rollback,
        elapsed_since_ready_s=round(submitted - pair["ready"], 3),
        last_audio_to_decision_s=round(submitted - max(emissions), 3)
        if emissions
        else None,
    )
    save(dest, dict(pair=pair, **result))
    efficient.decided(b, token, decision)
    return result
