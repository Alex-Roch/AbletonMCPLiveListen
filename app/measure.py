"""Compact numbers for a recorded take. Offline, so no playback and no Live access."""

import json
from pathlib import Path

import audio_clips
from listening import require

KEEP = (
    "integrated_lufs",
    "true_peak_dbtp",
    "loudness_range_lu",
    "crest_factor_db",
    "band_energy_percent",
    "stereo",
)


def describe(path):
    from MCP_Server.audio_analysis import analyze

    full = analyze(path)
    count = full.get("clipped_samples")
    # The analyzer counts from 0.9999. listen counts what reaches 16-bit full
    # scale. Say which, or the two look like a disagreement.
    observations = [
        f"{count} samples within 0.001 dB of full scale — likely clipping."
        if count and "samples at full scale" in x
        else x
        for x in full.get("observations", [])
    ]
    return dict(
        {k: full[k] for k in KEEP if k in full},
        observations=observations,
    )


def difference(a, b):
    """B minus A for every plain number both sides report."""
    out = {}
    for k in KEEP:
        x, y = a.get(k), b.get(k)
        if isinstance(x, dict) and isinstance(y, dict):
            rows = {
                n: round(y[n] - x[n], 2)
                for n in x
                if type(x[n]) in (int, float) and type(y.get(n)) in (int, float)
            }
            rows = {n: v for n, v in rows.items() if v}
            if rows:
                out[k] = rows
        elif type(x) in (int, float) and type(y) in (int, float) and x != y:
            out[k] = round(y - x, 2)
    return out


def against(path, reference):
    from MCP_Server.audio_analysis import load_audio
    from MCP_Server.mix_analysis import reference_report

    audio_clips.source(reference)
    r = reference_report(load_audio(path), load_audio(reference))
    return dict(
        compared_with=r["compared_with"],
        take_vs_reference=r["mix_vs_reference"],
        observations=r["observations"],
        eq_eight_settings=r["eq_eight_settings"],
    )


def folder(root, take):
    import uuid

    path = root / uuid.UUID(take).hex / "audio"
    require(
        (path / "quality.json").is_file() and (path / "range.wav").is_file(),
        "Audio released or missing. Listen again for a fresh take.",
    )
    require((path / "range.wav").resolve() == path / "range.wav", "Invalid take")
    return path / "range.wav"


def pair(root, ticket):
    import uuid

    record = root / (uuid.UUID(ticket).hex + "-pair.json")
    require(record.is_file() and record.resolve() == record, "Unknown pair")
    data = json.loads(record.read_text(encoding="utf8"))
    return [folder(root, Path(data[k]["directory"]).parent.name) for k in ("a", "b")]
