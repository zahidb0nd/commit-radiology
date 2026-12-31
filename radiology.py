#!/usr/bin/env python3
"""
commit-radiology — Zero-dependency Git repository forensics CLI.

Analyzes any local Git repository to surface:
  - Churn hotspots (frequently changed + high line volume files)
  - Temporal coupling (files that repeatedly change in the same commit)
  - Bus factor & knowledge silos (author ownership concentration)
  - 7x24 commit timing heatmap (late-night / weekend risk)
  - Fix-commit ratio & commit message quality signals
  - Self-contained interactive HTML X-ray report or JSON export
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import html
import json
import math
import os
import re
import subprocess
import sys
from typing import Dict, List, Tuple

MIT_LICENSE_NOTE = "MIT"
RECORD_SEP = "\x1e"
FIELD_SEP = "\x1f"
FIX_RE = re.compile(r"\b(fix|bug|hotfix|patch|revert|crash|broken|issue|error|regression)\b", re.I)


def run_git(repo: str, args: List[str]) -> str:
    proc = subprocess.run(
        ["git", "-C", repo] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git command failed ({' '.join(args)}): {proc.stderr.strip()}")
    return proc.stdout


def parse_commits(repo: str, since: str | None = None, limit: int | None = None) -> List[dict]:
    fmt = f"{RECORD_SEP}%H{FIELD_SEP}%an{FIELD_SEP}%aI{FIELD_SEP}%s"
    cmd = ["log", "--no-merges", f"--pretty=format:{fmt}", "--numstat"]
    if since:
        cmd.append(f"--since={since}")
    if limit:
        cmd.extend(["-n", str(limit)])

    raw = run_git(repo, cmd)
    commits: List[dict] = []
    for chunk in raw.split(RECORD_SEP):
        chunk = chunk.strip()
        if not chunk:
            continue
        lines = chunk.splitlines()
        header = lines[0].split(FIELD_SEP)
        if len(header) < 4:
            continue
        sha, author, iso_date, subject = header[0], header[1], header[2], header[3]
        try:
            ts = dt.datetime.fromisoformat(iso_date)
        except ValueError:
            ts = dt.datetime.now(dt.timezone.utc)

        files = []
        for line in lines[1:]:
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            added_s, deleted_s, path = parts[0], parts[1], parts[2]
            if added_s == "-" or deleted_s == "-":
                added, deleted = 0, 0
                is_binary = True
            else:
                added, deleted = int(added_s), int(deleted_s)
                is_binary = False
            files.append({"path": path, "added": added, "deleted": deleted, "binary": is_binary})

        commits.append(
            {
                "sha": sha[:8],
                "author": author.strip() or "unknown",
                "timestamp": ts,
                "subject": subject.strip(),
                "files": files,
            }
        )
    return commits


def analyze(repo: str, since: str | None = None, limit: int | None = None, top: int = 12, min_coupling: int = 2) -> dict:
    commits = parse_commits(repo, since=since, limit=limit)
    if not commits:
        return {
            "repo": os.path.basename(os.path.abspath(repo)),
            "total_commits": 0,
            "total_authors": 0,
            "bus_factor_50": 0,
            "bus_factor_80": 0,
            "fix_ratio": 0.0,
            "late_night_ratio": 0.0,
            "weekend_ratio": 0.0,
            "hotspots": [],
            "coupling": [],
            "silos": [],
            "authors": [],
            "heatmap": [[0] * 24 for _ in range(7)],
            "avg_subject_length": 0.0,
        }

    file_commits: Dict[str, int] = collections.Counter()
    file_added: Dict[str, int] = collections.Counter()
    file_deleted: Dict[str, int] = collections.Counter()
    file_authors: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    author_commits: collections.Counter = collections.Counter()
    author_churn: collections.Counter = collections.Counter()
    pair_counts: collections.Counter = collections.Counter()
    heatmap = [[0] * 24 for _ in range(7)]

    fix_commits = 0
    late_night = 0
    weekend = 0
    subject_lens = []

    now = max(c["timestamp"] for c in commits)

    for c in commits:
        author = c["author"]
        ts = c["timestamp"]
        author_commits[author] += 1
        heatmap[ts.weekday()][ts.hour] += 1

        if ts.hour >= 22 or ts.hour < 5:
            late_night += 1
        if ts.weekday() >= 5:
            weekend += 1
        if FIX_RE.search(c["subject"]):
            fix_commits += 1
        subject_lens.append(len(c["subject"]))

        age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
        recency_weight = math.exp(-age_days / 180.0)

        paths = []
        for f in c["files"]:
            p = f["path"]
            paths.append(p)
            churn = f["added"] + f["deleted"]
            file_commits[p] += 1
            file_added[p] += f["added"]
            file_deleted[p] += f["deleted"]
            file_authors[p][author] += max(1, churn) if not f["binary"] else 1
            author_churn[author] += churn

        # Skip giant reformats/initial bulk commits when computing temporal coupling
        unique_paths = sorted(set(paths))
        if 2 <= len(unique_paths) <= 25:
            for i in range(len(unique_paths)):
                for j in range(i + 1, len(unique_paths)):
                    pair_counts[(unique_paths[i], unique_paths[j])] += 1

    # Hotspots score: normalized commits * log(1 + churn)
    hotspots = []
    for p, cnt in file_commits.items():
        churn = file_added[p] + file_deleted[p]
        risk = round(cnt * math.log1p(churn + 1), 2)
        top_author, top_weight = file_authors[p].most_common(1)[0]
        total_weight = sum(file_authors[p].values())
        ownership = round((top_weight / total_weight) * 100.0, 1) if total_weight else 0.0
        hotspots.append(
            {
                "path": p,
                "commits": cnt,
                "added": file_added[p],
                "deleted": file_deleted[p],
                "churn": churn,
                "risk_score": risk,
                "top_author": top_author,
                "ownership_pct": ownership,
                "authors_count": len(file_authors[p]),
            }
        )
    hotspots.sort(key=lambda x: (-x["risk_score"], -x["commits"], x["path"]))

    # Temporal coupling
    coupling = []
    for (a, b), count in pair_counts.items():
        if count < min_coupling:
            continue
        denom = min(file_commits[a], file_commits[b])
        confidence = round((count / denom) * 100.0, 1) if denom else 0.0
        coupling.append({"file_a": a, "file_b": b, "co_changes": count, "confidence_pct": confidence})
    coupling.sort(key=lambda x: (-x["co_changes"], -x["confidence_pct"], x["file_a"]))

    # Knowledge silos: files with >= 2 commits and single author >= 85%
    silos = [h for h in hotspots if h["commits"] >= 2 and h["ownership_pct"] >= 85.0]

    # Bus factor calculation across commit share
    total_c = len(commits)
    ranked_authors = author_commits.most_common()
    cum = 0
    bf_50 = bf_80 = len(ranked_authors)
    found_50 = found_80 = False
    for idx, (_, cnt) in enumerate(ranked_authors, start=1):
        cum += cnt
        ratio = cum / total_c
        if not found_50 and ratio >= 0.50:
            bf_50 = idx
            found_50 = True
        if not found_80 and ratio >= 0.80:
            bf_80 = idx
            found_80 = True

    authors = [
        {
            "name": name,
            "commits": cnt,
            "share_pct": round((cnt / total_c) * 100.0, 1),
            "churn": author_churn[name],
        }
        for name, cnt in ranked_authors[:top]
    ]

    return {
        "repo": os.path.basename(os.path.abspath(repo)),
        "total_commits": total_c,
        "total_authors": len(ranked_authors),
        "bus_factor_50": bf_50,
        "bus_factor_80": bf_80,
        "fix_ratio": round((fix_commits / total_c) * 100.0, 1),
        "late_night_ratio": round((late_night / total_c) * 100.0, 1),
        "weekend_ratio": round((weekend / total_c) * 100.0, 1),
        "avg_subject_length": round(sum(subject_lens) / len(subject_lens), 1),
        "hotspots": hotspots[:top],
        "coupling": coupling[:top],
        "silos": silos[:top],
        "authors": authors,
        "heatmap": heatmap,
    }


def render_terminal(report: dict) -> str:
    lines = []
    lines.append("=" * 72)
    lines.append(f"  COMMIT RADIOLOGY  |  Repository: {report['repo']}")
    lines.append("=" * 72)
    lines.append(
        f"  Commits: {report['total_commits']}   Authors: {report['total_authors']}   "
        f"Bus Factor (50% / 80%): {report['bus_factor_50']} / {report['bus_factor_80']}"
    )
    lines.append(
        f"  Fix-commit ratio: {report['fix_ratio']}%   Late-night (22-05h): {report['late_night_ratio']}%   "
        f"Weekend: {report['weekend_ratio']}%"
    )
    lines.append("")

    if report["hotspots"]:
        lines.append("  CHURN HOTSPOTS (risk = commits * ln(churn + 2))")
        lines.append("  " + "-" * 68)
        max_risk = max(h["risk_score"] for h in report["hotspots"]) or 1.0
        for h in report["hotspots"]:
            bar_len = max(1, int((h["risk_score"] / max_risk) * 18))
            bar = "#" * bar_len
            lines.append(
                f"  {h['risk_score']:6.1f}  {bar:<18}  {h['commits']:3d}c  +{h['added']}/-{h['deleted']:<5}  {h['path']}"
            )
        lines.append("")

    if report["coupling"]:
        lines.append("  TEMPORAL COUPLING (files that frequently change together)")
        lines.append("  " + "-" * 68)
        for c in report["coupling"]:
            lines.append(
                f"  {c['co_changes']:2d}x ({c['confidence_pct']:5.1f}%)  {c['file_a']}  <-->  {c['file_b']}"
            )
        lines.append("")

    if report["silos"]:
        lines.append("  KNOWLEDGE SILOS (>= 85% single-author ownership)")
        lines.append("  " + "-" * 68)
        for s in report["silos"]:
            lines.append(f"  {s['ownership_pct']:5.1f}%  {s['top_author']:<20}  {s['path']}")
        lines.append("")

    lines.append("  Done. Use --html report.html for an interactive X-ray dashboard.")
    return "\n".join(lines)


def render_html(report: dict) -> str:
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    max_heat = max((v for row in report["heatmap"] for v in row), default=1) or 1

    # Heatmap cells
    heat_cells = []
    for d_idx, row in enumerate(report["heatmap"]):
        heat_cells.append(f'<div class="hm-label">{days[d_idx]}</div>')
        for h_idx, val in enumerate(row):
            intensity = val / max_heat
            alpha = 0.08 + intensity * 0.92 if val > 0 else 0.04
            heat_cells.append(
                f'<div class="hm-cell" style="background: rgba(56, 189, 248, {alpha:.2f})" '
                f'title="{days[d_idx]} {h_idx:02d}:00 — {val} commits"></div>'
            )

    max_risk = max((h["risk_score"] for h in report["hotspots"]), default=1.0) or 1.0
    hotspot_rows = "".join(
        f"""<tr>
          <td class="mono">{html.escape(h['path'])}</td>
          <td><div class="bar-wrap"><div class="bar" style="width:{(h['risk_score']/max_risk)*100:.1f}%"></div></div></td>
          <td class="num">{h['risk_score']}</td>
          <td class="num">{h['commits']}</td>
          <td class="num">+{h['added']} / -{h['deleted']}</td>
          <td>{html.escape(h['top_author'])} <span class="muted">({h['ownership_pct']}%)</span></td>
        </tr>"""
        for h in report["hotspots"]
    ) or '<tr><td colspan="6" class="muted">No hotspot data found.</td></tr>'

    coupling_rows = "".join(
        f"""<tr>
          <td class="mono">{html.escape(c['file_a'])}</td>
          <td class="mono">{html.escape(c['file_b'])}</td>
          <td class="num">{c['co_changes']}×</td>
          <td class="num">{c['confidence_pct']}%</td>
        </tr>"""
        for c in report["coupling"]
    ) or '<tr><td colspan="4" class="muted">No strongly coupled pairs detected.</td></tr>'

    author_rows = "".join(
        f"""<tr>
          <td>{html.escape(a['name'])}</td>
          <td class="num">{a['commits']}</td>
          <td class="num">{a['share_pct']}%</td>
          <td class="num">{a['churn']}</td>
        </tr>"""
        for a in report["authors"]
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Commit Radiology — {html.escape(report['repo'])}</title>
<style>
  :root {{
    --bg: #0b0f17; --card: #121826; --border: #232d42;
    --text: #e6edf7; --muted: #8b9bb4; --accent: #38bdf8; --warn: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: Inter, system-ui, sans-serif; background: var(--bg); color: var(--text); padding: 32px 20px; }}
  .wrap {{ max-width: 1120px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 28px; letter-spacing: -0.02em; }}
  .sub {{ color: var(--muted); margin-bottom: 24px; font-size: 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 14px; margin-bottom: 24px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .kpi .label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }}
  .kpi .val {{ font-size: 26px; font-weight: 700; margin-top: 6px; color: var(--accent); }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 20px; margin-bottom: 20px; overflow-x: auto; }}
  .card h2 {{ margin: 0 0 14px; font-size: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .muted {{ color: var(--muted); }}
  .bar-wrap {{ width: 140px; height: 8px; background: #1c2436; border-radius: 99px; overflow: hidden; }}
  .bar {{ height: 100%; background: linear-gradient(90deg, #38bdf8, #a78bfa); border-radius: 99px; }}
  .hm {{ display: grid; grid-template-columns: 40px repeat(24, 1fr); gap: 4px; align-items: center; }}
  .hm-label {{ font-size: 11px; color: var(--muted); }}
  .hm-cell {{ aspect-ratio: 1; border-radius: 4px; min-width: 12px; }}
  .two {{ display: grid; grid-template-columns: 1.4fr 1fr; gap: 20px; }}
  @media (max-width: 820px) {{ .two {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
  <div class="wrap">
    <h1>Commit Radiology X-Ray</h1>
    <div class="sub">Repository: <strong>{html.escape(report['repo'])}</strong> · Generated locally with zero external dependencies</div>

    <div class="grid">
      <div class="kpi"><div class="label">Total Commits</div><div class="val">{report['total_commits']}</div></div>
      <div class="kpi"><div class="label">Contributors</div><div class="val">{report['total_authors']}</div></div>
      <div class="kpi"><div class="label">Bus Factor (50% / 80%)</div><div class="val">{report['bus_factor_50']} / {report['bus_factor_80']}</div></div>
      <div class="kpi"><div class="label">Fix Commit Ratio</div><div class="val">{report['fix_ratio']}%</div></div>
      <div class="kpi"><div class="label">Late-Night (22–05h)</div><div class="val">{report['late_night_ratio']}%</div></div>
      <div class="kpi"><div class="label">Weekend Commits</div><div class="val">{report['weekend_ratio']}%</div></div>
    </div>

    <div class="card">
      <h2>Churn × Change Hotspots</h2>
      <table>
        <thead><tr><th>File</th><th>Risk</th><th class="num">Score</th><th class="num">Commits</th><th class="num">Churn</th><th>Primary Owner</th></tr></thead>
        <tbody>{hotspot_rows}</tbody>
      </table>
    </div>

    <div class="card">
      <h2>7 × 24 Commit Timing Heatmap</h2>
      <div class="hm">
        {"".join(heat_cells)}
      </div>
    </div>

    <div class="two">
      <div class="card">
        <h2>Temporal Coupling</h2>
        <table>
          <thead><tr><th>File A</th><th>File B</th><th class="num">Together</th><th class="num">Conf.</th></tr></thead>
          <tbody>{coupling_rows}</tbody>
        </table>
      </div>
      <div class="card">
        <h2>Contributor Concentration</h2>
        <table>
          <thead><tr><th>Author</th><th class="num">Commits</th><th class="num">Share</th><th class="num">Lines</th></tr></thead>
          <tbody>{author_rows}</tbody>
        </table>
      </div>
    </div>
  </div>
</body>
</html>
"""


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-dependency Git repository forensics CLI.")
    parser.add_argument("--repo", default=".", help="Path to Git repository (default: current dir)")
    parser.add_argument("--since", default=None, help="Git --since date filter (e.g. '6 months ago')")
    parser.add_argument("--limit", type=int, default=None, help="Max commits to analyze")
    parser.add_argument("--top", type=int, default=12, help="Max rows per section (default: 12)")
    parser.add_argument("--min-coupling", type=int, default=2, help="Min co-changes for temporal coupling")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    parser.add_argument("--html", default=None, help="Write standalone HTML X-ray dashboard to path")
    args = parser.parse_args(argv)

    try:
        report = analyze(args.repo, since=args.since, limit=args.limit, top=args.top, min_coupling=args.min_coupling)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.html:
        with open(args.html, "w", encoding="utf-8") as fh:
            fh.write(render_html(report))
        print(f"Wrote interactive X-ray report to {args.html}")

    if args.json:
        print(json.dumps(report, indent=2))
    elif not args.html:
        print(render_terminal(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
