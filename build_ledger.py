#!/usr/bin/env python3
"""Build a public forecast-ledger bundle from a JSON Lines file of forecasts.

CLI: python3 build_ledger.py INPUT.jsonl OUTDIR [--private FILE]
Public output is ledger.csv, scoreboard.md and reliability.svg. It holds our
question ids, question text, model probabilities, bare outcomes and resolution
times, plus scores computed from those alone. It holds no third-party line data
and nothing derived from it, not even an aggregate score.

Only rows from PUBLIC_MODELS are published. Other rows may carry a probability
copied or adjusted from a third-party price, so a new model stays unpublished
until someone checks how it computes its probability and adds it here.

--private writes an internal comparison report to FILE. FILE must be outside
OUTDIR and outside this directory. Never publish it.

Row rules: void rows are listed but never scored; graded means outcome in
(0, 1) with legacy booleans counting; a graded row without a readable
resolved_at is "unstamped" and not scored; awaiting means neither void nor
graded; log loss is clipped at 1e-15. A valid probability is a finite number
in [0, 1]. Standard library only; import has no side effects.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from datetime import datetime, timezone
from math import log
from pathlib import Path

EPS = 1e-15
NOISE_FLOOR = 30
PUBLIC_MODELS = frozenset({"cfb-elo-wiki-v1"})
FIELDS = ["question_id", "question", "probability", "outcome", "resolved_at"]
# The one question shape we publish: no URLs, prices or free-form commentary.
QUESTION = re.compile(r"Will [\w .'&()-]+ beat [\w .'&()-]+ on \d{4}-\d{2}-\d{2}\?")
# Last line of defence over the finished public text.
FORBIDDEN = re.compile(r"espn|draft\s*kings|fan\s*duel|moneyline|market|https?://(?!www\.w3\.org/)",
                       re.IGNORECASE)


def _probability(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value <= 1 else None


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _outcome(row):
    value = row.get("outcome")
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)) and value in (0, 1):
        return int(value)
    return None


def _void(row):
    return bool(row.get("void")) or str(row.get("status") or "").strip().lower() == "void"


def _question_id(question, model, made_at):
    # Ledger ids can embed a third-party event id, so derive ours from our own fields.
    key = json.dumps([question, model, made_at])
    return "afl-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _record(row):
    outcome = _outcome(row)
    resolved_at = _timestamp(row.get("resolved_at"))
    if _void(row):
        status = "void"
    elif outcome is None:
        status = "awaiting"
    elif resolved_at is None:
        status = "unstamped"
    else:
        status = "resolved"
    shown_outcome = {"void": "void", "awaiting": None}.get(status, outcome)
    model = row.get("model")
    public = isinstance(model, str) and model in PUBLIC_MODELS
    return {
        "status": status,
        "outcome": outcome,
        "public": public,
        "model_p": _probability(row.get("probability")),
        "market_p": _probability(row.get("market_probability")),
        "csv": {
            "question_id": _question_id(row.get("question"), model,
                                        row.get("made_at") or row.get("made")),
            "question": row.get("question"),
            "probability": _probability(row.get("probability")),
            "outcome": shown_outcome,
            "resolved_at": resolved_at.isoformat()
            if resolved_at and status == "resolved" else None,
        },
    }


def _brier(rows, key):
    return sum((row[key] - row["outcome"]) ** 2 for row in rows) / len(rows)


def _logloss(rows, key):
    total = 0.0
    for row in rows:
        correct = row[key] if row["outcome"] else 1.0 - row[key]
        total += -log(max(EPS, correct))
    return total / len(rows)


def _fmt(value):
    return "—" if value is None else f"{value:.4f}"


def _bins(rows):
    buckets = [[] for _ in range(5)]
    for row in rows:
        buckets[min(4, int(row["model_p"] * 5))].append(row)
    labels = [f"{start}–{start + 20}%" for start in range(0, 100, 20)]
    return list(zip(labels, buckets))


def _resolved(records):
    return [r for r in records if r["status"] == "resolved" and r["model_p"] is not None]


def _scoreboard(records, withheld, bad_lines):
    counts = {name: 0 for name in ("void", "awaiting", "unstamped", "resolved")}
    for record in records:
        counts[record["status"]] += 1
    resolved = _resolved(records)
    lines = [
        "# Forecast ledger scoreboard",
        "",
        f"Published rows: {len(records)}. Input rows not published (no publishable model): {withheld}."
        + (f" Malformed lines skipped: {bad_lines}." if bad_lines else ""),
        f"Published models: {', '.join(sorted(PUBLIC_MODELS))}.",
        "",
        "| Class | n |", "| --- | ---: |",
        f"| void | {counts['void']} |",
        f"| awaiting | {counts['awaiting']} |",
        f"| unstamped (graded, no readable resolved_at) | {counts['unstamped']} |",
        f"| resolved | {counts['resolved']} |",
        "",
        "Resolved rows with no valid probability, excluded from scoring: "
        f"{counts['resolved'] - len(resolved)}.",
        "Void rows are listed in the CSV but never scored.",
        "",
    ]
    if not resolved:
        lines += ["awaiting results", ""]
    else:
        lines += [
            "## Scores",
            "",
            "Lower is better for both.",
            "",
            "| n | Brier | Log loss |",
            "| ---: | ---: | ---: |",
            f"| {len(resolved)} | {_fmt(_brier(resolved, 'model_p'))} "
            f"| {_fmt(_logloss(resolved, 'model_p'))} |",
            "",
        ]
    lines += [
        "## Calibration",
        "",
        "| Forecast bin | n | Mean forecast | Observed rate |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label, bucket in _bins(resolved):
        if bucket:
            mean_p = sum(r["model_p"] for r in bucket) / len(bucket)
            rate = sum(r["outcome"] for r in bucket) / len(bucket)
            lines.append(f"| {label} | {len(bucket)} | {mean_p:.1%} | {rate:.1%} |")
        else:
            lines.append(f"| {label} | 0 | — | — |")
    lines += [""]
    if len(resolved) < NOISE_FLOOR:
        lines += [f"Scored n = {len(resolved)} is below {NOISE_FLOOR}; too few to judge "
                  "calibration or skill."]
    lines += ["These scores make no claim of edge, tamper-proofing or independent timestamps.", ""]
    return "\n".join(lines)


def _private_report(records):
    """Internal comparison against the logged third-party probability. Never publish."""
    paired = [r for r in _resolved(records) if r["market_p"] is not None]
    published = [r for r in paired if r["public"]]
    samples = [
        ("All rows with a comparison", paired),
        ("Published models", published),
        # Copies tie by construction, so differing forecasts are reported separately.
        ("All rows, forecast differs by more than 0.001",
         [r for r in paired if abs(r["model_p"] - r["market_p"]) > 0.001]),
    ]
    lines = [
        "# PRIVATE: market comparison. Do not publish, commit or share.",
        "",
        "The logged market probability is not verified as a closing line.",
        "",
        "| Sample | n | Model Brier | Market Brier | Model log loss | Market log loss |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, rows in samples:
        values = [_fmt(score(rows, key) if rows else None)
                  for score in (_brier, _logloss) for key in ("model_p", "market_p")]
        lines.append(f"| {label} | {len(rows)} | " + " | ".join(values) + " |")
    return "\n".join(lines) + "\n"


def _reliability_svg(resolved):
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="310" height="195" '
        'viewBox="0 0 310 195" role="img">',
        "<title>Model calibration: mean forecast against observed outcome rate, five bins</title>",
        '<path d="M35 15 V155 H275 M35 155 L275 15" fill="none" stroke="#888"/>',
        '<text x="120" y="182" fill="currentColor" font-size="11">model probability</text>',
        '<text x="6" y="20" fill="currentColor" font-size="11">observed rate</text>',
    ]
    for label, bucket in _bins(resolved):
        if not bucket:
            continue
        mean_p = sum(r["model_p"] for r in bucket) / len(bucket)
        rate = sum(r["outcome"] for r in bucket) / len(bucket)
        parts.append(
            f'<circle cx="{35 + 240 * mean_p:.1f}" cy="{155 - 140 * rate:.1f}" '
            f'r="5" fill="#267788"><title>{label}, n={len(bucket)}</title></circle>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _cell(value):
    if value is None:
        return ""
    return repr(value) if isinstance(value, float) else value


def load_rows(path):
    records, bad = [], 0
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                bad += 1
                continue
            if isinstance(row, dict):
                records.append(_record(row))
            else:
                bad += 1
    return records, bad


def _csv_text(records):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=FIELDS, lineterminator="\r\n")
    writer.writeheader()
    for record in records:
        writer.writerow({field: _cell(record["csv"][field]) for field in FIELDS})
    return buffer.getvalue()


def write_bundle(records, bad_lines, outdir):
    published = [r for r in records if r["public"]]
    seen = set()
    for record in published:
        question, ident = record["csv"]["question"], record["csv"]["question_id"]
        if not isinstance(question, str) or not QUESTION.fullmatch(question):
            raise ValueError(f"refusing to publish question text {question!r}")
        if ident in seen:
            raise ValueError(f"duplicate published forecast: {question!r}")
        seen.add(ident)
    files = {
        "ledger.csv": _csv_text(published),
        "scoreboard.md": _scoreboard(published, len(records) - len(published), bad_lines),
        "reliability.svg": _reliability_svg(_resolved(published)),
    }
    # Check everything before writing anything.
    for name, text in files.items():
        found = FORBIDDEN.search(text)
        if found:
            raise ValueError(f"refusing to write {name}: contains {found.group()!r}")
    outdir.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (outdir / name).write_bytes(text.encode("utf-8"))
    return len(published)


def _private_path(path, outdir):
    target = path.resolve()
    for public in (outdir.resolve(), Path(__file__).resolve().parent):
        if target.is_relative_to(public):
            raise ValueError(f"--private file must be outside {public}")
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path, help="prediction ledger JSONL")
    parser.add_argument("outdir", type=Path, help="directory for the three public files")
    parser.add_argument("--private", type=Path, metavar="FILE",
                        help="also write the internal comparison to FILE; never publish it")
    args = parser.parse_args(argv)
    records, bad = load_rows(args.input)
    try:
        private = _private_path(args.private, args.outdir) if args.private else None
        count = write_bundle(records, bad, args.outdir)
    except ValueError as error:
        parser.error(str(error))
    if private:
        private.parent.mkdir(parents=True, exist_ok=True)
        private.write_text(_private_report(records), encoding="utf-8")
    print(f"published {count} of {len(records)} rows to {args.outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
