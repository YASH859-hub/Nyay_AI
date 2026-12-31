"""Experimental historical rate baseline. Never used to authorize actions."""
from collections import defaultdict


def fit(rows):
    counts = defaultdict(lambda: [0, 0])
    for category, late in rows:
        counts[category][0] += int(late)
        counts[category][1] += 1
    return dict(counts)


def estimate(category, counts, minimum=5):
    late, total = counts.get(category, (0, 0))
    if total < minimum:
        late = sum(v[0] for v in counts.values())
        total = sum(v[1] for v in counts.values())
        source = "all_categories"
    else:
        source = "category"
    return {"late_fraction": late / total if total else None,
            "sample_size": total, "source": source, "experimental": True}
