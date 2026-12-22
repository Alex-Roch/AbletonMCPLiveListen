"""Release superseded auditions, never imported samples or arbitrary project files."""

import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from listening import require, save

COPIES = ("range.wav", "with-tail.wav")
MATCHED = ("matched-A.wav", "matched-B.wav")


def read(path):
    require(path.resolve(strict=True) == path, "Linked receipt")
    return json.loads(path.read_text(encoding="utf8"))


def project_root(b):
    for parent in b.expected.parents:
        if parent != parent.parent and (parent / "Ableton Project Info").is_dir():
            return parent
    return b.expected.parent


def inventory(b):
    folder = project_root(b) / "Samples" / "Recorded"
    if folder.resolve() != folder or os.getenv("AMLL_KEEP_AUDIO") == "1":
        return None
    try:
        return set(folder.iterdir())
    except FileNotFoundError:
        return set()
    except OSError:
        return None


def stamp(path, sha=None):
    info = path.stat()
    require(
        path.resolve() == path
        and info.st_nlink == 1
        and stat.S_ISREG(info.st_mode)
        and info.st_ino
        and not getattr(info, "st_file_attributes", 0) & 0x400,
        "Linked audio",
    )
    if not sha:
        with path.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(ino=info.st_ino, size=info.st_size, modified=info.st_mtime_ns, sha=sha)


def record(b, run, report, previous):
    """Only a fresh recording from the verified temporary recorder can qualify."""
    if os.getenv("AMLL_KEEP_AUDIO") == "1":
        return
    raw = Path(report["raw"])
    project = project_root(b)
    files = {
        name: stamp(run / "audio" / name)
        for name in COPIES
        if (run / "audio" / name).is_file()
    }
    if (
        previous is not None
        and raw not in previous
        and raw.parent == project / "Samples" / "Recorded"
        and raw == Path(read(run / "recorded.json")["file_path"])
        and re.fullmatch(
            r"MCP Rec master \d+ \[\d{4}-\d\d-\d\d \d{6}\]\.(wav|aiff?)", raw.name, re.I
        )
    ):
        files["raw"] = stamp(raw, report["raw_sha256"])
    save(run / "owned.json", dict(files=files, project=str(project)))


def matched(folder):
    if (folder.parent / "owned.json").is_file():
        save(folder.parent / "matched.json", {n: stamp(folder / n) for n in MATCHED})


def references(b):
    """Read all visible clip sources, including Session slots and nested Simpler."""
    from bridge import check_copy
    from samplers import fingerprint_samples

    state = b.inspect()
    check_copy(state["song"], b.expected)
    tracks = state["tracks"]
    sources = fingerprint_samples(b, tracks)
    regular = [f"id {t['$id']}" for t in tracks if not t["is_foldable"]]
    slots = b.read_many(
        [(p + " clip_slots", "has_clip") for p in regular], [" clip_slots"]
    )
    lanes = b.read_many([(p + " take_lanes", "name") for p in regular])
    clips = b.read_many(
        [
            (f"id {lane['$id']} arrangement_clips", "is_midi_clip")
            for group in lanes
            for lane in group
        ]
    )
    audio = [
        f"id {c['$id']}" for t in tracks for c in t["clips"] if not c["is_midi_clip"]
    ]
    audio.extend(
        f"id {c['$id']}" for row in clips for c in row if c["is_midi_clip"] is not True
    )
    for track, row in zip(regular, slots, strict=True):
        for i, slot in enumerate(row):
            require(type(slot["has_clip"]) is bool, "Unknown slot")
            if slot["has_clip"]:
                audio.append(f"{track} clip_slots {i} clip")
    files = b.read_many([(p, "is_audio_clip file_path") for p in audio])
    for clip in files:
        require(type(clip["is_audio_clip"]) is bool, "Unknown clip")
        if clip["is_audio_clip"]:
            sources.append(clip["file_path"])
    require(
        all(isinstance(p, str) and Path(p).is_absolute() for p in sources),
        "Unknown media path",
    )
    return {Path(p).resolve() for p in sources}


def check_project(project, paths):
    # Also respect references in saved siblings, backups and staged versions.
    # Only newly written Sets could have adopted a newly created recording.
    since = min(p.stat().st_birthtime_ns for p in paths)

    def fail(exc):
        raise exc

    for root, _, names in os.walk(project, onerror=fail):
        for name in names:
            if not name.lower().endswith(".als"):
                continue
            path = Path(root) / name
            if path.stat().st_mtime_ns < since - 2_000_000_000:
                continue
            with gzip.open(path, "rb") as stream:
                data = stream.read(128 * 1024**2 + 1)
            require(len(data) <= 128 * 1024**2, "Large Set, skip cleanup")
            data = data.lower()
            for p in paths:
                if p.name.lower().encode() in data:
                    yield p


def remove_owned(path, receipt):
    """Check and delete through the same exclusive handle. Busy files stay put."""
    import win32con as c
    import win32file as w

    require(stamp(path, receipt["sha"]) == receipt, "Audio changed")
    h = w.CreateFile(
        str(path), c.GENERIC_READ | c.DELETE, 0, None, c.OPEN_EXISTING, 0x00200000, None
    )  # FILE_FLAG_OPEN_REPARSE_POINT
    try:
        info = w.GetFileInformationByHandle(h)
        require(
            not info[0] & 0x400
            and info[7] == 1
            and (info[8] << 32 | info[9]) == receipt["ino"],
            "Replaced audio",
        )
        digest = hashlib.sha256()
        while block := w.ReadFile(h, 1024 * 1024)[1]:
            digest.update(block)
        require(digest.hexdigest() == receipt["sha"], "Audio content changed")
        w.SetFileInformationByHandle(h, w.FileDispositionInfo, True)
    finally:
        h.Close()
    return receipt["size"]


def candidates(b, take, only_matched):
    run = b.folder / uuid.UUID(take).hex
    if not (run / "owned.json").is_file():
        return
    owned = read(run / "owned.json")
    project = project_root(b)
    require(Path(owned["project"]) == project, "Wrong project")
    files = owned["files"]
    if not only_matched:
        if "raw" in files:
            raw = Path(read(run / "recorded.json")["file_path"])
            report = read(run / "audio" / "quality.json")
            require(
                raw.parent == project / "Samples" / "Recorded"
                and raw == Path(report["raw"])
                and raw.name.lower().startswith("mcp rec master ")
                and files["raw"]["sha"] == report["raw_sha256"],
                "Wrong recording",
            )
            yield raw, files["raw"]
        for name in COPIES:
            if name in files:
                yield run / "audio" / name, files[name]
    if (run / "matched.json").is_file():
        matched_files = read(run / "matched.json")
        for name in MATCHED:
            yield run / "audio" / name, matched_files[name]


def take_id(take):
    return uuid.UUID(Path(take["directory"]).parent.name).hex


def delete(b, tokens, matched_only, summary):
    """Remove owned recordings of these takes that no Set refers to."""
    targets = {
        p: receipt
        for token in tokens | matched_only
        for p, receipt in candidates(b, token, token not in tokens)
        if p.exists()
    }
    remove(b, targets, summary)


def remove(b, targets, summary):
    if not targets:
        return
    from bridge import check_copy

    project = project_root(b)
    require((project / "Ableton Project Info").is_dir(), "Unknown project boundary")
    protected = set(check_project(project, targets))
    protected.update(references(b))
    check_copy(b.song(), b.expected)
    for path, receipt in targets.items():
        try:
            require(path not in protected, "Media still referenced")
            summary["freed_bytes"] += remove_owned(path, receipt)
        except Exception:
            summary["skipped"] += 1


def release(b, files, previous):
    """Drop the single tracks of a mix report once they are measured."""
    summary = dict(freed_bytes=0, skipped=0)
    if os.getenv("AMLL_KEEP_AUDIO") == "1" or previous is None:
        return summary
    try:
        folder = project_root(b) / "Samples" / "Recorded"
        targets = {
            p: stamp(p)
            for p in files
            if p not in previous
            and p.parent == folder
            and re.fullmatch(
                r"MCP Rec part\d+ \d+ \[\d{4}-\d\d-\d\d \d{6}\]\.(wav|aiff?)",
                p.name,
                re.I,
            )
        }
        remove(b, targets, summary)
    except Exception as exc:
        summary["deferred"] = f"Old audio kept: {exc or type(exc).__name__}"
    return summary


def discard(b, takes):
    """Drop recordings whose audio has already been delivered."""
    summary = dict(freed_bytes=0, skipped=0)
    if os.getenv("AMLL_KEEP_AUDIO") != "1" and takes:
        try:
            delete(b, {take_id(t) for t in takes}, set(), summary)
        except Exception as exc:
            summary["deferred"] = f"Old audio kept: {exc or type(exc).__name__}"
    return summary


def rotate(b, *, context=None, ticket=None, choice=None):
    """Keep the newest context and winner. Never fail an already committed edit."""
    summary = dict(freed_bytes=0, skipped=0)
    if os.getenv("AMLL_KEEP_AUDIO") == "1":
        return dict(retained=True)
    try:
        discard = set()
        matched_only = set()
        if ticket:
            pair_file = b.folder / (uuid.UUID(ticket).hex + "-pair.json")
            if not pair_file.exists():
                return summary
            pair = read(pair_file)
            require(
                pair["ticket"] == uuid.UUID(ticket).hex
                and choice in ("keep", "revert", "refine"),
                "Wrong decision",
            )
            a, after = (take_id(pair[k]) for k in ("a", "b"))
            winner, loser = (after, a) if choice == "keep" else (a, after)
            discard.add(loser)
            matched_only.add(after)
            kind = "winner"
        else:
            winner, kind = take_id(context), "context"
        pointer = b.folder / ("latest-" + kind + ".json")
        prior = read(pointer)["take"] if pointer.exists() else None
        rollback = (
            ticket and (b.folder / (uuid.UUID(ticket).hex + "-rollback.json")).exists()
        )
        if not rollback or prior == after:
            if prior:
                discard.add(prior)
            tmp = b.folder / (uuid.uuid4().hex + ".tmp")
            save(tmp, dict(take=winner))
            tmp.replace(pointer)
        discard.discard(winner)
        other = b.folder / ("latest-" + ("context" if ticket else "winner") + ".json")
        if other.exists():
            other_id = read(other)["take"]
            if not ticket or choice == "keep" or other_id != loser:
                discard.discard(other_id)
        if getattr(b, "mix_cache", None):
            discard.discard(take_id(b.mix_cache[2]))
        delete(b, discard, matched_only, summary)
    except Exception as exc:
        # The take itself is good. Its superseded audio just stays on disk.
        summary["deferred"] = f"Old audio kept: {exc or type(exc).__name__}"
    return summary
