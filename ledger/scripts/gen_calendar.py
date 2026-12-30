#!/usr/bin/env python3
"""Generate embedded built-in trading calendar CSV + metadata from calendar.json.

Usage: python3 scripts/gen_calendar.py <calendar.json> <output_dir>

Only the Python standard library is used. The source is validated (format,
strictly increasing, unique) before writing:
  <output_dir>/trading_days.csv   one YYYY-MM-DD per line, UTF-8, trailing newline
  <output_dir>/metadata.json      coverage/count/sha256 metadata
"""
import datetime as _dt
import hashlib
import json
import os
import re
import sys

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CALENDAR_ID = "builtin-1990-2027"
CALENDAR_VERSION = "v1"


def fail(msg: str) -> None:
    print("gen_calendar: " + msg, file=sys.stderr)
    raise SystemExit(1)


def main() -> None:
    if len(sys.argv) != 3:
        fail("usage: gen_calendar.py <calendar.json> <output_dir>")
    src_path, out_dir = sys.argv[1], sys.argv[2]

    try:
        with open(src_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception as exc:  # noqa: BLE001
        fail(f"read source {src_path}: {exc}")

    if not isinstance(payload, dict) or not isinstance(payload.get("days"), list):
        fail("source JSON must be an object with a 'days' array")

    days = payload["days"]
    if not days:
        fail("days array is empty")

    seen = set()
    prev = None
    for i, day in enumerate(days):
        if not isinstance(day, str) or not DATE_RE.match(day):
            fail(f"row {i}: invalid date format {day!r} (want YYYY-MM-DD)")
        try:
            d = _dt.date.fromisoformat(day)
        except ValueError:
            fail(f"row {i}: invalid calendar date {day!r}")
        if d.isoformat() != day:
            fail(f"row {i}: non-canonical date {day!r}")
        if day in seen:
            fail(f"row {i}: duplicate date {day}")
        if prev is not None and day <= prev:
            fail(f"row {i}: dates not strictly increasing ({prev} then {day})")
        seen.add(day)
        prev = day

    csv_bytes = ("\n".join(days) + "\n").encode("utf-8")
    sha = hashlib.sha256(csv_bytes).hexdigest()
    metadata = {
        "id": CALENDAR_ID,
        "version": CALENDAR_VERSION,
        "source": os.path.basename(src_path),
        "coverage_start": days[0],
        "coverage_end": days[-1],
        "trading_day_count": len(days),
        "csv_sha256": sha,
        "generated_from": "scripts/gen_calendar.py (Python standard library) generated from calendar.json; CSV is UTF-8 with one YYYY-MM-DD per line",
    }

    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, "trading_days.csv")
    meta_path = os.path.join(out_dir, "metadata.json")
    with open(csv_path, "wb") as f:
        f.write(csv_bytes)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"wrote {csv_path} ({len(days)} days, sha256={sha})")
    print(f"wrote {meta_path}")


if __name__ == "__main__":
    main()
