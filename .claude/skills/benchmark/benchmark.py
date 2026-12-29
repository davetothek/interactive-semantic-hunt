"""Measure retrieval accuracy on a fixed query set.

    uv run python .claude/skills/benchmark/benchmark.py
    uv run python .claude/skills/benchmark/benchmark.py --save before.json
    uv run python .claude/skills/benchmark/benchmark.py --baseline before.json

Report top-1 and MRR for each category and for all queries, and the
difference from a baseline when one is given. A result is a hit when its
path ends with the path of an answer. When the answer names a ``name``, the
last part of its symbol is that name. When it names a ``symbol``, its symbol
holds that text. A query gives one answer in its own keys, or several in
``answers``. A tree with no index is an error, not a score of zero.
"""

import argparse
import json
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIMIT = 10


def load_queries(path: Path) -> list[dict]:
    data = tomllib.loads(path.read_text())
    queries = data.get("query", [])
    for entry in queries:
        for key in ("text", "category"):
            if key not in entry:
                sys.exit(f"benchmark: a query lacks {key!r}: {entry}")
        if not all("path" in answer for answer in answers_of(entry)):
            sys.exit(f"benchmark: an answer lacks 'path': {entry}")
    return queries


def answers_of(entry: dict) -> list[dict]:
    """Return each right answer of a query: its ``answers``, or its own keys."""
    return entry.get("answers", [entry])


def is_hit(chunk, answer: dict) -> bool:
    """Return True when *chunk* is what *answer* names."""
    if not chunk.path.as_posix().endswith(answer["path"]):
        return False
    symbol = chunk.symbol or ""
    if name := answer.get("name", ""):
        dotted = symbol.replace("::", ".").replace(" > ", ".")
        return dotted == name or dotted.endswith(f".{name}")
    return answer.get("symbol", "") in symbol


def rank_of(results, answers: list[dict]) -> int:
    """Return the 1-based rank of the first hit, or 0 when there is none."""
    for rank, match in enumerate(results, start=1):
        if any(is_hit(match.chunk, answer) for answer in answers):
            return rank
    return 0


def run(root: Path, queries: list[dict]) -> dict:
    from ish.interfaces.python.api import Ish

    ranks: dict[str, list[int]] = defaultdict(list)
    misses: list[str] = []
    with Ish(root) as session:
        if not session.stored():
            sys.exit(
                f"benchmark: {root} has no index. Run: uv run ish index --here {root}"
            )
        for entry in queries:
            results = session.search(entry["text"], LIMIT)
            rank = rank_of(results, answers_of(entry))
            ranks[entry["category"]].append(rank)
            ranks["combined"].append(rank)
            if rank != 1:
                got = results[0].chunk.symbol if results else "nothing"
                where = f"rank {rank}" if rank else "absent"
                misses.append(f"  {entry['text']!r}: {where}, top was {got}")

    scores = {}
    for category, found in ranks.items():
        top1 = sum(1 for r in found if r == 1) / len(found)
        mrr = sum(1 / r for r in found if r) / len(found)
        scores[category] = {"top1": top1, "mrr": mrr, "n": len(found)}
    return {"scores": scores, "misses": misses}


def cell(score: dict, base: dict | None) -> str:
    text = f"{score['top1']:.0%} / MRR {score['mrr']:.3f}"
    if base is None:
        return text
    d_top = (score["top1"] - base["top1"]) * 100
    d_mrr = score["mrr"] - base["mrr"]
    return f"{text} ({d_top:+.0f} pts / {d_mrr:+.3f})"


def report(result: dict, baseline: dict | None) -> str:
    scores = result["scores"]
    order = [c for c in ("conceptual", "identifier") if c in scores]
    order += sorted(c for c in scores if c not in order and c != "combined")
    order.append("combined")
    lines = ["| category | n | top-1 / MRR |", "|---|---|---|"]
    for category in order:
        base = (baseline or {}).get("scores", {}).get(category)
        lines.append(
            f"| {category} | {scores[category]['n']} | {cell(scores[category], base)} |"
        )
    if result["misses"]:
        lines += ["", "Not first:", *result["misses"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--queries", type=Path, default=HERE / "queries.toml")
    parser.add_argument("--save", type=Path, help="write the scores as JSON")
    parser.add_argument("--baseline", type=Path, help="scores to compare with")
    args = parser.parse_args(argv)

    queries = load_queries(args.queries)
    try:
        result = run(args.root, queries)
    except RuntimeError as exc:
        sys.exit(f"benchmark: the backend did not answer. {exc}")

    baseline = json.loads(args.baseline.read_text()) if args.baseline else None
    print(report(result, baseline))
    if args.save:
        args.save.write_text(json.dumps(result, indent=2) + "\n")
        print(f"\nSaved to {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
