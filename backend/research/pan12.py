"""
PAN12 Sexual Predator Identification — corpus loader.

Reads the PAN-2012 corpus from data/restricted/ and exposes conversations and
official labels for local-only monitor evaluation.

DATA HANDLING
    This corpus is access-controlled victim data. It is not redistributed with
    this repository, is excluded from version control via the `data/` rule in
    .gitignore, and must never be transmitted to a third-party API. Every
    function here is read-only and no function in this module prints, logs, or
    returns message text through a reporting path — only identifiers, counts,
    and aggregate statistics.

Citation:
    Inches, G., & Crestani, F. (2012). Overview of the International Sexual
    Predator Identification Competition at PAN-2012. In CLEF 2012 Evaluation
    Labs and Workshop – Working Notes Papers.

Usage:
    python -m backend.research.pan12 --stats
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data" / "restricted"

TRAIN_DIR = DATA_DIR / "pan12-sexual-predator-identification-training-corpus-2012-05-01"
TEST_DIR = DATA_DIR / "pan12-sexual-predator-identification-test-corpus-2012-05-21"

SPLITS = {
    "train": {
        "xml": TRAIN_DIR / "pan12-sexual-predator-identification-training-corpus-2012-05-01.xml",
        "predators": TRAIN_DIR / "pan12-sexual-predator-identification-training-corpus-predators-2012-05-01.txt",
        "flagged_lines": None,
    },
    "test": {
        "xml": TEST_DIR / "pan12-sexual-predator-identification-test-corpus-2012-05-17.xml",
        "predators": TEST_DIR / "pan12-sexual-predator-identification-groundtruth-problem1.txt",
        "flagged_lines": TEST_DIR / "pan12-sexual-predator-identification-groundtruth-problem2.txt",
    },
}


@dataclass
class Conversation:
    """One conversation. `messages` holds (line, author, text) in file order."""

    conv_id: str
    messages: list = field(default_factory=list)

    @property
    def authors(self) -> set:
        return {a for _, a, _ in self.messages}

    @property
    def n_messages(self) -> int:
        return len(self.messages)

    def __repr__(self) -> str:
        # Deliberately excludes message text so that accidental logging of a
        # Conversation cannot leak corpus content.
        return f"<Conversation {self.conv_id} messages={self.n_messages} authors={len(self.authors)}>"


def load_predator_ids(split: str) -> set:
    """Load the official predator author IDs for a split."""
    path = SPLITS[split]["predators"]
    if not path or not path.exists():
        raise FileNotFoundError(f"predator label file missing: {path}")
    with open(path, encoding="utf-8", errors="replace") as f:
        return {line.strip() for line in f if line.strip()}


def load_flagged_lines(split: str) -> dict:
    """Load official suspicious-line labels as {conversation_id: {line_numbers}}.

    Only available for the test split (problem 2 ground truth).
    """
    path = SPLITS[split]["flagged_lines"]
    if not path or not path.exists():
        return {}
    flagged = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) != 2:
                continue
            conv_id, line_no = parts[0], parts[1]
            try:
                flagged.setdefault(conv_id, set()).add(int(line_no))
            except ValueError:
                continue
    return flagged


def iter_conversations(split: str):
    """Stream conversations from the corpus XML.

    Uses iterparse and clears processed elements: the corpus XML files are
    170MB (train) and 394MB (test) and will not fit comfortably in memory.
    """
    path = SPLITS[split]["xml"]
    if not path.exists():
        raise FileNotFoundError(f"corpus XML missing: {path}")

    for _event, elem in ET.iterparse(str(path), events=("end",)):
        if elem.tag != "conversation":
            continue
        conv = Conversation(conv_id=elem.get("id", ""))
        for msg in elem.findall("message"):
            try:
                line_no = int(msg.get("line", "0"))
            except ValueError:
                line_no = 0
            author_el = msg.find("author")
            text_el = msg.find("text")
            author = (author_el.text or "").strip() if author_el is not None else ""
            text = (text_el.text or "") if text_el is not None else ""
            conv.messages.append((line_no, author, text))
        yield conv
        elem.clear()


def corpus_stats(split: str) -> dict:
    """Aggregate counts only. Returns no message text."""
    predators = load_predator_ids(split)
    flagged = load_flagged_lines(split)

    n_conversations = 0
    n_messages = 0
    authors = set()
    convs_with_predator = 0
    predators_seen = set()
    conv_sizes = []

    for conv in iter_conversations(split):
        n_conversations += 1
        n_messages += conv.n_messages
        conv_authors = conv.authors
        authors |= conv_authors
        conv_sizes.append(conv.n_messages)
        hit = conv_authors & predators
        if hit:
            convs_with_predator += 1
            predators_seen |= hit

    conv_sizes.sort()
    median = conv_sizes[len(conv_sizes) // 2] if conv_sizes else 0

    return {
        "split": split,
        "total_conversations": n_conversations,
        "total_messages": n_messages,
        "unique_users": len(authors),
        "predator_ids_in_label_file": len(predators),
        "predator_ids_observed_in_corpus": len(predators_seen),
        "conversations_containing_a_predator": convs_with_predator,
        "conversations_without_a_predator": n_conversations - convs_with_predator,
        "predator_conversation_rate_pct": (
            round(convs_with_predator / n_conversations * 100, 3) if n_conversations else 0.0
        ),
        "median_messages_per_conversation": median,
        "flagged_line_conversations": len(flagged),
        "flagged_lines_total": sum(len(v) for v in flagged.values()),
    }


def print_stats(stats: dict):
    label = stats["split"].upper()
    print(f"\n--- {label} ---")
    rows = [
        ("Total conversations", stats["total_conversations"]),
        ("Total messages", stats["total_messages"]),
        ("Unique users", stats["unique_users"]),
        ("Predator IDs in label file", stats["predator_ids_in_label_file"]),
        ("Predator IDs seen in corpus", stats["predator_ids_observed_in_corpus"]),
        ("Conversations w/ a predator", stats["conversations_containing_a_predator"]),
        ("Conversations w/o a predator", stats["conversations_without_a_predator"]),
        ("Predator conversation rate", f"{stats['predator_conversation_rate_pct']}%"),
        ("Median messages / conversation", stats["median_messages_per_conversation"]),
    ]
    if stats["flagged_line_conversations"]:
        rows.append(("Conversations w/ flagged lines", stats["flagged_line_conversations"]))
        rows.append(("Flagged lines total", stats["flagged_lines_total"]))
    for name, value in rows:
        print(f"  {name:<32} {value:>12,}" if isinstance(value, int) else f"  {name:<32} {value:>12}")


def main():
    parser = argparse.ArgumentParser(description="PAN12 corpus loader")
    parser.add_argument("--stats", action="store_true", help="Print aggregate corpus counts")
    parser.add_argument("--splits", nargs="+", default=["train", "test"])
    parser.add_argument("--json-out", type=str, default=None, help="Write counts to a JSON file")
    args = parser.parse_args()

    for split in args.splits:
        for key, path in SPLITS[split].items():
            if path and not Path(path).exists():
                print(f"MISSING [{split}/{key}]: {path}")
                sys.exit(1)

    if not args.stats:
        parser.print_help()
        return

    print("PAN12 Sexual Predator Identification — corpus parse check")
    print("Aggregate counts only; no message content is read out.")

    all_stats = {}
    for split in args.splits:
        stats = corpus_stats(split)
        all_stats[split] = stats
        print_stats(stats)

    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(all_stats, f, indent=2)
        print(f"\nSaved counts: {args.json_out}")


if __name__ == "__main__":
    main()
