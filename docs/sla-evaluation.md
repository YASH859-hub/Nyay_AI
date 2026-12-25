# Experimental SLA baseline

Run `python -m scripts.evaluate_prediction --output artifacts/metrics/sla.json` from the root.

The label is elapsed calendar days strictly greater than the row's SLA. Only records with a valid resolution date are evaluated. The cutoff is the 80th percentile of submission dates among completed rows. Training excludes outcomes not yet known at the cutoff. The holdout includes submissions at or after it. Category historical rates are used at a 0.5 threshold, with a pooled fallback for fewer than five examples. No resolution fields or final status are features.

The included sample has 496 completed and 304 unknown outcomes. The split uses 392 training and 100 holdout rows; four completed records cross the cutoff and are excluded from training. The historical baseline has 10 missed breaches, precision 0.687, recall 0.851 and F1 0.760. The deadline comparator flags all cases at deadline and is not an early prediction. These results are synthetic and subject to selection bias. Use deterministic warnings for operations.
