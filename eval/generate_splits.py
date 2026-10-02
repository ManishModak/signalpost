"""Generate reproducible, non-overlapping dev and holdout sets for Signalpost."""

from __future__ import annotations

import gzip
import json
import random
from pathlib import Path


def generate_splits(
    universe_path: str | Path = "signalpost-universe.jsonl.gz",
    eval_dir: str | Path = "eval",
    count_per_split: int = 100,
    seed: int = 20260823,
) -> dict[str, str]:
    universe = Path(universe_path)
    output_dir = Path(eval_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    opener = gzip.open if universe.suffix == ".gz" else open
    with opener(universe, "rt", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]

    total = len(rows)
    if 2 * count_per_split > total:
        raise ValueError(f"Universe has {total} rows, cannot sample {2 * count_per_split}")

    rng = random.Random(seed)
    sampled = rng.sample(rows, 2 * count_per_split)

    dev_rows = sampled[:count_per_split]
    holdout_rows = sampled[count_per_split:]

    for row in dev_rows:
        row["evaluation_split"] = "development"

    for row in holdout_rows:
        row["evaluation_split"] = "held_out"

    dev_path = output_dir / "dev.jsonl"
    holdout_path = output_dir / "holdout.jsonl"

    with dev_path.open("w", encoding="utf-8") as handle:
        for row in dev_rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    with holdout_path.open("w", encoding="utf-8") as handle:
        for row in holdout_rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    metadata = {
        "seed": seed,
        "universe_rows": total,
        "dev_count": len(dev_rows),
        "holdout_count": len(holdout_rows),
        "overlap": len(set(r["organisation_number"] for r in dev_rows) & set(r["organisation_number"] for r in holdout_rows)),
        "dev_with_website": sum(1 for r in dev_rows if r.get("website")),
        "holdout_with_website": sum(1 for r in holdout_rows if r.get("website")),
    }

    meta_path = output_dir / "splits_metadata.json"
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"Generated {dev_path} ({len(dev_rows)} rows) and {holdout_path} ({len(holdout_rows)} rows)")
    print(f"Metadata: {json.dumps(metadata)}")
    return {"dev": str(dev_path), "holdout": str(holdout_path)}


if __name__ == "__main__":
    generate_splits()
