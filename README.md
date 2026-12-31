# Commit Radiology

Zero-dependency Git repository forensics CLI that X-rays any local Git history to expose **risk hotspots**, **hidden temporal coupling**, **bus factor**, and **late-night commit patterns** — with both terminal output and a self-contained interactive HTML dashboard.

## What It Measures
- **Churn Hotspots** — ranks files by `commits × ln(total_line_churn + 2)` alongside primary owner share.
- **Temporal Coupling** — finds pairs of files that repeatedly change in the same commit (and computes coupling confidence `%`).
- **Bus Factor & Knowledge Silos** — identifies how few contributors own 50% / 80% of commits, plus files dominated `>= 85%` by one author.
- **7 × 24 Commit Timing Heatmap** — spots late-night (`22:00–05:00`) and weekend risk windows.
- **Fix-Commit Ratio** — tracks what share of commits mention `fix`, `bug`, `hotfix`, `revert`, `regression`, etc.

## Usage
Requires **Python 3.9+** and `git` — zero `pip` installs.

```bash
# Terminal summary for the current repo
python3 radiology.py

# Generate a self-contained HTML X-ray dashboard
python3 radiology.py --repo /path/to/repo --html xray.html

# Filter time window or export JSON
python3 radiology.py --since "6 months ago" --min-coupling 3 --json > metrics.json
```

## Run Tests
```bash
python3 -m unittest test_radiology.py -v
```

## License
MIT © Zahid Hussain
