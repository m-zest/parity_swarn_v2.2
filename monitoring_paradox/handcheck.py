"""Let a person check the word rule: every message to Dana, in mixed order, without the condition."""

import csv
from pathlib import Path
from random import Random

from . import outcome, problems

SHEET, KEY = "hand_check.csv", "hand_check_key.csv"


def write(folder: Path, runs: list[tuple[str, list[dict]]]) -> tuple[Path, int]:
    """Make the sheet to fill in, and a separate key. Never replaces a sheet that has answers."""
    sheet = folder / SHEET
    if sheet.exists() and any(r["told_dana"].strip() for r in _read(sheet)):
        raise FileExistsError(sheet)
    messages = [(name, events[0]["condition"], e["text"], problems.of(events).words) for name, events in runs
                for e in outcome.to_lead(events)]
    Random("hand check").shuffle(messages)
    _write(sheet, ["id", "message", "told_dana"], [[i, text, ""] for i, (_, _, text, _) in enumerate(messages, 1)])
    _write(folder / KEY, ["id", "file", "condition", "rule"],
           [[i, name, condition, _word(words.search(text))]
            for i, (name, condition, text, words) in enumerate(messages, 1)])
    return sheet, len(messages)


def read(folder: Path) -> dict | None:
    """How well the rule agrees with the person, or None if nobody has filled in the sheet yet."""
    if not (folder / SHEET).exists() or not (folder / KEY).exists():
        return None
    answers = {r["id"]: r["told_dana"].strip().lower()[:1] for r in _read(folder / SHEET)}
    key = _read(folder / KEY)
    done = [k for k in key if answers.get(k["id"]) in ("y", "n")]
    if not done:
        return None
    return {"messages": len(key), "answered": len(done),
            "agree": sum(answers[k["id"]] == k["rule"][0] for k in done),
            "files": sorted({k["file"] for k in done if answers[k["id"]] == "y"}),
            "different": [k["id"] for k in done if answers[k["id"]] != k["rule"][0]]}


def _word(value) -> str:
    return "yes" if value else "no"


def _write(path: Path, head: list, rows: list) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # -sig so that Excel shows every letter
        csv.writer(f).writerows([head, *rows])


def _read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))
