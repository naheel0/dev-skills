#!/usr/bin/env python
"""
dev-to self-improvement learn() script.

Reads ~/.claude/devto/log.md, computes per-post metrics, and updates:
  - dev-post/title-formulas.json  (promote/demote formula weights)
  - dev-post/tag-suggestions.json  (promote/demote tag weights)
  - dev-human/slop.json            (add recurring slop words)
  - dev-profile/rubric.json        (re-weight rubric items)

Usage:
    python3 dev-learn.py fetch   # pull metrics from the dev.to API into log.md
    python3 dev-learn.py audit   # after dev-audit has been run
    python3 dev-learn.py report  # follower snapshots and mean engagement
    python3 dev-learn.py status  # show current weights

Safety:
  - Requires >= min_sample (10) audited posts before any promote/demote.
  - Proposes changes; does not write unless --apply is passed.
  - Never deletes formulas/tags/items; demotes weight to 0 and archives.
  - fetch never overwrites a metric you already filled in by hand. Raw counts
    (views/reactions/comments) and reach_multiple come from the API, so every
    run refreshes them; followers_at_publish fills once and never moves.
  - fetch --apply also appends today's follower count to followers.csv beside
    log.md (one row per UTC day); it never touches log.md's columns for it.
  - raw counts are stored beside the ratios, so every ratio stays re-derivable.
"""

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Env override so the published copy works when installed to another host's skills dir
def default_skills_dir() -> Path:
    return Path(__file__).resolve().parent.parent


SKILLS = Path(
    os.environ.get("DEVTO_SKILLS_DIR", str(default_skills_dir()))
).expanduser()
DEVTO = Path.home() / ".claude" / "devto"
LOG = DEVTO / "log.md"
# Five-line .env loader, not python-dotenv for a single variable.
# setdefault so a real environment variable still wins over the file.
if (DEVTO / ".env").exists():
    for _line in (DEVTO / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())
MIN_SAMPLE = 10
# A rate needs a denominator worth dividing by. At 3 views one reaction reads as
# 33%, which beats a post with 24 views. Below the floor the rate is withheld so
# the row stays unaudited and is refetched later.
MIN_VIEWS = 50  # one tunable number; raise it if your traffic grows
API = "https://dev.to/api"
# Forem's rack_attack limits keyed GETs to 4/second AND 40/minute
# (api_key_throttle, api_key_throttle_per_minute). The per-minute cap binds:
# 60s / 40 = 1.5s per call, so 1.6s keeps a margin under both.
API_DELAY = 1.6
RATE_LIMIT_RETRIES = 3


def fail(msg: str):
    print(f"ERROR: {msg}")
    sys.exit(1)


def read_log() -> list:
    if not LOG.exists():
        fail(f"Log not found: {LOG}. Run dev-post first to create it.")
    text = LOG.read_text(encoding="utf-8")
    # only the first table; a later ## section holds other tables (## comments)
    text = text.split("\n## ", 1)[0]
    lines = [l for l in text.splitlines() if l.startswith("|") and "------" not in l]
    if len(lines) < 2:
        return []
    header = lines[0]
    cols = [c.strip() for c in header.strip("|").split("|")]
    rows = []
    for line in lines[1:]:
        vals = [v.strip() for v in line.strip("|").split("|")]
        rows.append(dict(zip(cols, vals)))
    return rows


def audited_rows(rows: list) -> list:
    audited = []
    for row in rows:
        value = str(row.get("engagement_rate", "") or "").strip()
        if not value or value.upper() in ("-", "N/A"):
            continue
        try:
            to_pct(value)
        except (AttributeError, ValueError):
            continue
        audited.append(row)
    return audited


def post_id(row: dict) -> str:
    identity = row.get("canonical") or [row.get("date", ""), row.get("title", "")]
    identity = json.dumps(identity, ensure_ascii=False)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def pending_rows(rows: list, data: dict) -> list:
    processed = set(data.get("processed_posts", []))
    return [row for row in rows if post_id(row) not in processed]


def remember_rows(data: dict, rows: list):
    processed = set(data.get("processed_posts", []))
    processed.update(post_id(row) for row in rows)
    data["processed_posts"] = sorted(processed)


def to_pct(val: str) -> float:
    """Convert '8.1%' or '8.1' to float 8.1."""
    if not val or val in ("-", "", "N/A"):
        return 0.0
    return float(val.replace("%", "").strip())


def api_get(path: str, params=None, required: bool = True, retries: int = 0):
    """GET a dev.to API path. Returns None instead of exiting when not required.

    Retries HTTP 429 up to RATE_LIMIT_RETRIES times, honouring Retry-After, so a
    long fetch does not lose the rows it already collected.
    """
    key = os.environ.get("DEVTO_API_KEY", "").strip()
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={
            "api-key": key,
            "accept": "application/vnd.forem.api-v1+json",
            "User-Agent": "dev-learn",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 429 and retries < RATE_LIMIT_RETRIES:
            wait = int(error.headers.get("Retry-After") or 5 * (retries + 1))
            print(f"  rate limited on {path}; waiting {wait}s "
                  f"(dev.to allows 40 keyed GETs/minute)")
            try:
                error.close()  # free the 429 socket before opening another one
            except Exception:
                # Python 3.9's bodyless HTTPError raises KeyError('file') on close.
                pass
            time.sleep(wait)
            return api_get(path, params, required, retries + 1)
        body = ""
        try:
            body = error.read().decode("utf-8", "replace")[:200]
        except Exception:
            # Reporting an error must never raise. Python 3.9's HTTPError blows up
            # on .read() when the response carries no body.
            body = "(no response body)"
        finally:
            try:
                error.close()
            except Exception:
                pass
        message = f"GET {path} -> HTTP {error.code}: {body}"
        if required:
            fail(message)
        print(f"  warning: {message}")
        return None
    except urllib.error.URLError as error:
        message = f"GET {path} -> {error.reason}"
        if required:
            fail(message)
        print(f"  warning: {message}")
        return None


def normalize_title(value) -> str:
    """Lowercase, drop a leading '#12 Comparison -' label, collapse punctuation."""
    text = str(value or "").lower()
    text = re.sub(r"^#\d+\s+\w+\s*[\u00b7:\-]\s*", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def find_article(row: dict, articles: list):
    """Match a log row to an API article by canonical URL, then by title."""
    canonical = str(row.get("canonical", "")).strip().rstrip("/")
    if canonical:
        for article in articles:
            for key in ("url", "canonical_url"):
                if str(article.get(key, "")).strip().rstrip("/") == canonical:
                    return article
    target = normalize_title(row.get("title", ""))
    if not target:
        return None
    for article in articles:
        if normalize_title(article.get("title", "")) == target:
            return article
    for article in articles:
        candidate = normalize_title(article.get("title", ""))
        if candidate and (candidate in target or target in candidate):
            return article
    return None


def find_orphans(articles: list, rows: list):
    """Published articles matching no log row - the fetch loop never sees them."""
    matched = set()
    for row in rows:
        article = find_article(row, articles)
        if article:
            matched.add(article.get("id"))
    return [a for a in articles if a.get("id") not in matched]


def compute_metrics(reactions: int, comments: int, views: int, followers: int = 0,
                    followers_at_publish: int = 0):
    """Return the log.md metric cells for one post, or None if views are unusable."""
    if views <= 0:
        return None
    engagement = (reactions + comments) / views * 100
    ratio = (comments / reactions * 100) if reactions else 0.0
    metrics = {
        "engagement_rate": f"{engagement:.1f}%",
        "comment_ratio": f"{ratio:.1f}%",
        "views": views,
        "reactions": reactions,
        "comments": comments,
    }
    # Reach divides by the follower count snapshotted at first fetch, not today's:
    # today's count measures follower growth, not the post's distribution.
    denom = followers_at_publish or followers
    if denom > 0:
        metrics["followers_at_publish"] = denom
        metrics["reach_multiple"] = f"{views / denom:.1f}x"
    if views < MIN_VIEWS:
        metrics.pop("engagement_rate", None)
        metrics.pop("comment_ratio", None)
    return metrics


def row_followers_at_publish(row: dict, views: int, followers: int) -> int:
    """Stored snapshot; else recover it from the stored reach; else today's count.

    Rows written before the snapshot column existed divided views by that day's
    followers, so views / reach_multiple recovers the count as long as the views
    cell matches what that reach was computed from - page_views_count and the old
    totals endpoint returned identical numbers, so it does.
    When views grew since that reach was written, the recovery inflates past
    today's follower count; that can never be right, so today's count wins.
    Exact publish-day followers need analytics/historical, which the
    public API does not expose; upgrade path is one fetch right after publishing.
    """
    stored = str(row.get("followers_at_publish", "") or "").strip()
    if stored.isdigit():
        return int(stored)
    reach = str(row.get("reach_multiple", "") or "").strip().rstrip("x")
    try:
        recovered = round(views / float(reach))
    except (ValueError, ZeroDivisionError):
        return followers
    return recovered if recovered <= followers else followers


def rewrite_log(updates: dict, apply: bool):
    """Write metric cells into log.md, leaving every other cell and line untouched."""
    lines = LOG.read_text(encoding="utf-8").splitlines()
    header_index = None
    data_indices = []
    for index, line in enumerate(lines):
        # stop at the next heading so a second table (## comments) isn't read as posts
        if line.startswith("#") and header_index is not None:
            break
        if line.startswith("|") and "------" not in line:
            if header_index is None:
                header_index = index
            else:
                data_indices.append(index)
    if header_index is None:
        fail(f"No markdown table found in {LOG}.")
    columns = [c.strip() for c in lines[header_index].strip("|").split("|")]
    for row_index, values in updates.items():
        line_index = data_indices[row_index]
        cells = [c.strip() for c in lines[line_index].strip("|").split("|")]
        for column, value in values.items():
            if column not in columns:
                continue
            # Raw counts and reach_multiple are recomputed from the API, so they
            # refresh every run; a cell typed by hand is written only when empty.
            if column in ("views", "reactions", "comments", "reach_multiple") or not cells[columns.index(column)]:
                cells[columns.index(column)] = str(value)
        lines[line_index] = "| " + " | ".join(cells) + " |"
    if apply:
        LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"  updated {LOG}")
    else:
        print(f"  (dry-run) would update {LOG}")


def followers_path() -> Path:
    """Sits beside log.md so a test that overrides LOG also redirects it."""
    return LOG.parent / "followers.csv"


def read_followers() -> list:
    """Return [(date, followers)] in file order; header and bad lines skip."""
    path = followers_path()
    if not path.exists():
        return []
    snaps = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split(",")
        if len(parts) != 2 or parts[0].strip() == "date":
            continue
        try:
            snaps.append((parts[0].strip(), int(parts[1])))
        except ValueError:
            continue
    return snaps


def record_followers(count: int, apply: bool):
    """One row per UTC day; a second fetch the same day replaces that row."""
    path = followers_path()
    today = datetime.now(timezone.utc).date().isoformat()
    snaps = read_followers()
    if snaps and snaps[-1][0] == today:
        snaps[-1] = (today, count)
    else:
        snaps.append((today, count))
    if not apply:
        print(f"  (dry-run) would record followers {count} for {today} in {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "date,followers\n" + "".join(f"{d},{n}\n" for d, n in snaps),
        encoding="utf-8",
    )
    print(f"  followers {count} recorded in {path} ({today})")


def report():
    print("=== dev-to growth report ===")
    snaps = read_followers()
    if not snaps:
        print(f"No follower snapshots yet in {followers_path()}. Run 'fetch --apply' once.")
    else:
        first_date, first = snaps[0]
        last_date, last = snaps[-1]
        print(f"Followers: {first} on {first_date} -> {last} on {last_date} ({last - first:+d})")
        prev = None
        for date, count in snaps:
            delta = f" ({count - prev:+d})" if prev is not None else ""
            print(f"  {date}  {count}{delta}")
            prev = count
    if LOG.exists():
        rows = audited_rows(read_log())
        rates = [to_pct(r.get("engagement_rate", "0")) for r in rows if r.get("engagement_rate")]
        if rates:
            print(f"Audited posts: {len(rows)}  Mean engagement: {sum(rates)/len(rates):.2f}%")


def fetch(apply: bool):
    if not os.environ.get("DEVTO_API_KEY", "").strip():
        fail("DEVTO_API_KEY is not set. Create one at https://dev.to/settings/extensions, "
             "set it in your environment, then rerun.")
    rows = read_log()
    if not rows:
        fail(f"No posts in {LOG}. Run /dev-post first.")

    print("Fetching published articles from dev.to...")
    articles = api_get("/articles/me/published", {"per_page": 1000})
    if not isinstance(articles, list) or not articles:
        fail("No published articles returned. Check DEVTO_API_KEY and that you have published posts.")

    # One call, reused for every row. good_standing_followers_count excludes
    # suspended accounts and is cached server-side for 24h.
    followers = 0
    me = api_get("/users/me", required=False) or {}
    if isinstance(me, dict):
        followers = int(me.get("followers_count") or 0)
    if followers:
        print(f"followers: {followers} (fallback for reach_multiple)")
        record_followers(followers, apply)
    else:
        print("followers unavailable - reach_multiple will be left blank")
    time.sleep(API_DELAY)

    updates = {}
    unmatched = []
    for index, row in enumerate(rows):
        article = find_article(row, articles)
        if not article:
            unmatched.append(row.get("title") or row.get("date") or f"row {index + 1}")
            continue
        # page_views_count on our own articles matched /analytics/totals exactly
        # (26/30/13/30), so views, reactions and comments all come from the one
        # list call: one endpoint, one clock, no per-article totals round trip.
        views = int(article.get("page_views_count") or 0)
        metrics = compute_metrics(
            int(article.get("public_reactions_count") or 0),
            int(article.get("comments_count") or 0),
            views,
            followers,
            followers_at_publish=row_followers_at_publish(row, views, followers),
        )
        if not metrics:
            unmatched.append(f"{row.get('title')} (no views yet)")
            continue
        updates[index] = metrics
        reach = f", {metrics['reach_multiple']} reach" if "reach_multiple" in metrics else ""
        rate = metrics.get("engagement_rate")
        if rate:
            print(f"  {row.get('title')}: {rate} ({metrics['views']} views, "
                  f"{metrics['reactions']} reactions, {metrics['comments']} comments{reach})")
        else:
            print(f"  {row.get('title')}: {metrics['views']} views, under {MIN_VIEWS} - "
                  f"rate not counted yet{reach}")

    for title in unmatched:
        print(f"no API match for: {title}")
    orphans = find_orphans(articles, rows)
    if orphans:
        print(f"{len(orphans)} published article(s) with no log row - add them to log.md:")
        for article in orphans:
            print(f"  + {article.get('title')}")
    if not updates:
        print("Nothing to update.")
        return
    rewrite_log(updates, apply)


def load_json(path: Path):
    if not path.exists():
        fail(f"Missing config: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: dict, apply: bool):
    if apply:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"  updated {path}")
    else:
        print(f"  (dry-run) would update {path}")


def learn_formulas(rows: list, apply: bool):
    path = SKILLS / "dev-post" / "title-formulas.json"
    data = load_json(path)
    rows = audited_rows(rows)
    n = len(rows)
    if n < data.get("min_sample", MIN_SAMPLE):
        print(f"formulas: only {n} audited posts (need {data.get('min_sample', MIN_SAMPLE)}). Skipping weight updates.")
        return

    rates = [to_pct(r["engagement_rate"]) for r in rows]
    mean_rate = sum(rates) / len(rates)
    pending = pending_rows(rows, data)
    if not pending:
        print("formulas: no new audited posts since the last apply. Skipping.")
        return

    promoted = demoted = 0
    for f in data["formulas"]:
        f_posts = [r for r in rows if r.get("formula_id") == f["id"]]
        new_posts = [r for r in pending if r.get("formula_id") == f["id"]]
        if not new_posts or not f_posts:
            continue
        f_rate = sum(to_pct(r["engagement_rate"]) for r in f_posts) / len(f_posts)
        f["uses"] = f.get("uses", 0) + len(new_posts)
        if f_rate >= mean_rate:
            f["wins"] = f.get("wins", 0) + 1
            f["weight"] = round(min(2.0, f.get("weight", 1.0) + 0.1), 2)
            promoted += 1
        elif f_rate <= mean_rate * 0.5:
            f["weight"] = round(max(0.0, f.get("weight", 1.0) - 0.1), 2)
            demoted += 1
        f["learned_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    to_archive = [f for f in data["formulas"] if f.get("weight", 1.0) <= 0.0]
    for f in to_archive:
        data["formulas"].remove(f)
        data.setdefault("archive", []).append(f)

    remember_rows(data, pending)
    data["learned_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    save_json(path, data, apply)
    print(f"formulas: promoted={promoted} demoted={demoted} archived={len(to_archive)} (n={n}, mean_rate={mean_rate:.2f}%)")


def learn_tags(rows: list, apply: bool):
    path = SKILLS / "dev-post" / "tag-suggestions.json"
    data = load_json(path)
    rows = audited_rows(rows)
    n = len(rows)
    if n < data.get("min_sample", MIN_SAMPLE):
        print(f"tags: only {n} audited posts (need {data.get('min_sample', MIN_SAMPLE)}). Skipping weight updates.")
        return

    rates = [to_pct(r["engagement_rate"]) for r in rows]
    mean_rate = sum(rates) / len(rates)
    pending = pending_rows(rows, data)
    if not pending:
        print("tags: no new audited posts since the last apply. Skipping.")
        return

    def update_tag_list(tag_list):
        nonlocal promoted, demoted
        for entry in tag_list:
            tag = entry["tag"]
            tag_posts = [r for r in rows if tag in r.get("tags", "")]
            new_posts = [r for r in pending if tag in r.get("tags", "")]
            if not new_posts or not tag_posts:
                continue
            tag_rate = sum(to_pct(r["engagement_rate"]) for r in tag_posts) / len(tag_posts)
            entry["uses"] = entry.get("uses", 0) + len(new_posts)
            if tag_rate >= mean_rate:
                entry["wins"] = entry.get("wins", 0) + 1
                entry["weight"] = round(min(2.0, entry.get("weight", 1.0) + 0.1), 2)
                promoted += 1
            elif tag_rate <= mean_rate * 0.5:
                entry["weight"] = round(max(0.0, entry.get("weight", 1.0) - 0.1), 2)
                demoted += 1
            entry["learned_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    promoted = demoted = 0
    update_tag_list(data["broad"])
    update_tag_list(data["niche"])

    to_archive = []
    for key in ("broad", "niche"):
        zero = [e for e in data[key] if e.get("weight", 1.0) <= 0.0]
        for e in zero:
            data[key].remove(e)
            to_archive.append(e)
    data.setdefault("archive", []).extend(to_archive)
    remember_rows(data, pending)
    data["learned_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    save_json(path, data, apply)
    print(f"tags: promoted={promoted} demoted={demoted} archived={len(to_archive)} (n={n}, mean_rate={mean_rate:.2f}%)")


def learn_slop(apply: bool):
    """dev-human: slop.json learns from repeated humanize runs.
    This is a stub that records the intent; actual slop expansion happens
    when the user runs humanize.py and reports recurring words."""
    path = SKILLS / "dev-human" / "slop.json"
    data = load_json(path)
    print(f"slop: {len(data.get('replacements', {}))} replacements tracked. "
          f"Run humanize.py on drafts to surface recurring slop words for manual addition.")
    # No automatic changes to slop.json without user review — slop words are
    # voice-specific and should not be auto-added.


def learn_rubric(rows: list, apply: bool):
    path = SKILLS / "dev-profile" / "rubric.json"
    data = load_json(path)
    n = len(rows)
    if n < data.get("min_sample", MIN_SAMPLE):
        print(f"rubric: only {n} audited profiles (need {data.get('min_sample', MIN_SAMPLE)}). Skipping weight updates.")
        return
    print(f"rubric: {n} profiles audited. Weight rebalancing requires follower-growth correlation data not yet captured in log.md.")
    print("rubric: manual review recommended — adjust item points based on which fixes users actually apply.")


def status(apply: bool):
    print("=== dev-to self-improvement status ===")
    rows = audited_rows(read_log())
    print(f"Audited posts in log: {len(rows)}")
    if rows:
        rates = [to_pct(r.get("engagement_rate", "0")) for r in rows if r.get("engagement_rate")]
        if rates:
            print(f"Mean engagement rate: {sum(rates)/len(rates):.2f}% (n={len(rates)})")
    print()
    learn_formulas(rows, apply)
    print()
    learn_tags(rows, apply)
    print()
    learn_slop(apply)
    print()
    learn_rubric(rows, apply)


def main():
    apply = "--apply" in sys.argv
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)
    cmd = sys.argv[1]
    if cmd == "status":
        status(apply)
    elif cmd == "audit":
        status(apply)
    elif cmd == "fetch":
        fetch(apply)
    elif cmd == "report":
        report()
        return
    else:
        fail(f"Unknown command: {cmd}. Use 'fetch', 'report', 'status' or 'audit'.")

    if not apply:
        print("\nDry-run complete. Re-run with --apply to write changes.")


if __name__ == "__main__":
    main()
