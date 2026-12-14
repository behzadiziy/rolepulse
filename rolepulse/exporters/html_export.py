"""HTML output — the human-readable report, grouped by track."""

import html
from datetime import datetime
from pathlib import Path

from ..domain.scoring import effective_score
from ..domain.tracks import TRACK_COLOR, TRACK_ORDER
from ..models import Job

HOT_THRESHOLD = 40
FRESH_DAYS = 2

PAGE = """<!doctype html><meta charset="utf-8">
<title>Job matches — {date}</title>
<style>
 body{{font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
      max-width:1080px;margin:2rem auto;padding:0 1rem;color:#1a1a1a}}
 h1{{font-size:1.6rem;margin-bottom:.2rem}}
 h2{{font-size:1.1rem;margin:2rem 0 .7rem;padding-bottom:.3rem;border-bottom:2px solid #ddd}}
 .sub{{color:#666;margin-bottom:1rem;font-size:.9rem}}
 .job{{border:1px solid #e3e3e3;border-left:4px solid #ccc;border-radius:6px;
       padding:.85rem 1rem;margin-bottom:.6rem}}
 .job.hot{{background:#fffdf5;border-color:#e8c66a;border-left-color:#d99b0e}}
 .t{{font-weight:600;font-size:1.02rem}}
 .t a{{color:#0a58ca;text-decoration:none}} .t a:hover{{text-decoration:underline}}
 .meta{{color:#555;font-size:.85rem;margin:.25rem 0}}
 .badge{{display:inline-block;border-radius:4px;padding:1px 8px;font-size:.75rem;
         margin-right:.35rem;color:#fff}}
 .src{{background:#eef;color:#445}}
 .sc{{float:right;font-weight:700;font-size:1.05rem}}
 .kw{{color:#777;font-size:.78rem;margin-top:.3rem}}
 @media (prefers-color-scheme: dark){{
   body{{background:#141414;color:#e8e8e8}}
   .job{{border-color:#333;background:#1c1c1c}}
   .job.hot{{background:#241f10;border-color:#6b5a22}}
   .t a{{color:#7aa7ff}} .meta{{color:#aaa}} .sub,.kw{{color:#999}}
   h2{{border-color:#333}}
 }}
</style>
<h1>{count} matches</h1>
<div class="sub">Generated {date} &middot; big number = rank score (match quality decayed by age)
 &middot; compare only <i>within</i> a track</div>
{body}
"""

CARD = """<div class="job {hot}" style="border-left-color:{color}">
  <span class="sc" style="color:{color}">{rank}<span style="font-size:.62rem;color:#999;font-weight:400"> / raw {raw}</span></span>
  <div class="t"><a href="{url}" target="_blank" rel="noopener">{title}</a></div>
  <div class="meta"><b>{company}</b> &middot; {location} &middot; <b style="color:{age_color}">{age}</b></div>
  <span class="badge src">{source}</span>
  <div class="kw">{keywords}</div>
</div>"""


def write_html(jobs: list[Job], path: Path) -> Path:
    blocks = []
    for track in TRACK_ORDER:
        group = [j for j in jobs if j.track == track]
        if not group:
            continue
        color = TRACK_COLOR.get(track, "#555")
        rows = [f'<h2 style="color:{color}">{html.escape(track)} &mdash; {len(group)}</h2>']
        rows += [_card(job, color) for job in group]
        blocks.append("\n".join(rows))

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        PAGE.format(
            count=len(jobs),
            date=datetime.now().strftime("%Y-%m-%d %H:%M"),
            body="\n".join(blocks) or "<p>Nothing new.</p>",
        ),
        encoding="utf-8",
    )
    return path


def _card(job: Job, color: str) -> str:
    age = job.age_days
    return CARD.format(
        hot="hot" if job.score >= HOT_THRESHOLD else "",
        color=color,
        rank=round(effective_score(job)),
        raw=job.score,
        url=html.escape(job.url, quote=True),
        title=html.escape(job.title),
        company=html.escape(job.company),
        location=html.escape(job.location or "n/a"),
        age_color="#c0392b" if age <= FRESH_DAYS else "#666",
        age="today" if age == 0 else f"{job.age_label} ago",
        source=html.escape(job.source),
        keywords=html.escape(", ".join(job.hits[:10])),
    )
