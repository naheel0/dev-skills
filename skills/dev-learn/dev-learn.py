#!/usr/bin/env python
"""
dev-to self-improvement learn() script.

One local loop for dev.to publishing, stdlib only:
  import  - add your published dev.to articles to the post log
  fetch   - pull views, reactions, comments and followers from the dev.to API
  audit   - recalculate formula/tag weights from your own audited posts
  report  - follower snapshots, mean engagement and the current weights
  add     - append one logged post without hand-editing a markdown table
  log-event - record a comment, reply, profile fix/skip or slop note
  init    - create the state database, seed defaults, print next steps
  doctor  - check key, schema, configs, sibling skills and log health
  migrate - (re)build the state database from log.md and legacy JSON files

State lives in DEVTO_HOME (default ~/.claude/devto):
  devto.db     SQLite source of truth for posts, weights, evidence, events
  log.md       human-readable / agent-editable mirror of the posts table
  weights.json generated weights the other skills read
  followers.csv generated follower snapshot mirror
  .env         optional DEVTO_API_KEY=... (also loaded from the environment)

Learning is evidence-gated:
  - needs min_sample (10) audited posts before any weight moves
  - a formula/tag needs at least 3 audited posts before its own weight moves
  - its recency-weighted mean is shrunk toward the account baseline (k=3)
  - promote when shrunk >= 1.25x baseline, demote when <= 0.5x, else hold
  - weights are 1.1 / 1.0 / 0.9; nothing is deleted or archived
  - formula IDs and tag names are matched exactly, never by substring
  - dry-run by default; --apply writes weights and evidence

Nothing here posts, edits or deletes anything on dev.to.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# --------------------------------------------------------------------------- constants

SCHEMA_VERSION = "2"
MIN_SAMPLE = 10
MIN_VIEWS = 50
MIN_TACTIC_USES = 3
SHRINK_K = 3.0
PROMOTE_RATIO = 1.25
DEMOTE_RATIO = 0.5
WEIGHT_PROMOTE = 1.1
WEIGHT_HOLD = 1.0
WEIGHT_DEMOTE = 0.9
HALF_LIFE_DAYS = 180.0

API = "https://dev.to/api"
# Forem's rack_attack limits keyed GETs to 4/second AND 40/minute
# (api_key_throttle, api_key_throttle_per_minute). The per-minute cap binds:
# 60s / 40 = 1.5s per call, so 1.6s keeps a margin under both.
API_DELAY = 1.6
RATE_LIMIT_RETRIES = 3

COLUMNS = [
    "date", "title", "formula_id", "tags", "cover", "canonical", "series", "published",
    "views", "reactions", "comments", "followers_at_publish", "engagement_rate",
    "comment_ratio", "reach_multiple", "human_score", "audit_rank", "first line",
]
REFRESHABLE = ("views", "reactions", "comments", "reach_multiple")

CONFIG_FILES = {
    "formulas": ("dev-post", "title-formulas.json"),
    "tags": ("dev-post", "tag-suggestions.json"),
    "rubric": ("dev-profile", "rubric.json"),
    "slop": ("dev-human", "slop.json"),
}


def default_skills_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def skills_dir() -> Path:
    override = os.environ.get("DEVTO_SKILLS_DIR", "").strip()
    return Path(override).expanduser() if override else default_skills_dir()


def devto_home() -> Path:
    override = os.environ.get("DEVTO_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".claude" / "devto"


def log_path() -> Path:
    return devto_home() / "log.md"


def db_path() -> Path:
    return devto_home() / "devto.db"


def weights_path() -> Path:
    return devto_home() / "weights.json"


def followers_path() -> Path:
    return devto_home() / "followers.csv"


def report_path() -> Path:
    return devto_home() / "report.md"


def config_path(kind: str) -> Path:
    folder, filename = CONFIG_FILES[kind]
    return skills_dir() / folder / filename


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def fail(msg: str):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def write_utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def load_env():
    """Load DEVTO_API_KEY etc. from ~/.claude/devto/.env without overriding real env vars.

    Handles KEY=value, export KEY=value, quoted values and comments.
    """
    env_file = devto_home() / ".env"
    if not env_file.is_file():
        return
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def api_key() -> str:
    load_env()
    return os.environ.get("DEVTO_API_KEY", "").strip()


# --------------------------------------------------------------------------- config


def load_config(kind: str):
    """Return the packaged config dict, or None when the sibling skill is absent."""
    path = config_path(kind)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        fail(f"Cannot read {path}: {error}")


def formulas_config():
    return load_config("formulas") or {"formulas": [], "min_sample": MIN_SAMPLE}


def tags_config():
    return load_config("tags") or {"broad": [], "niche": [], "max": 4, "min_sample": MIN_SAMPLE}


def rubric_config():
    return load_config("rubric") or {"items": [], "min_sample": MIN_SAMPLE}


def load_json(path: Path, default=None):
    if not Path(path).is_file():
        return default
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- parsing / formatting


def to_pct(val) -> float:
    """Convert '8.1%' or '8.1' to float 8.1."""
    if not val or str(val).strip() in ("-", "", "N/A"):
        return 0.0
    return float(str(val).replace("%", "").strip())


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


def normalize_title(value) -> str:
    """Lowercase, drop a leading '#12 Comparison -' label, collapse punctuation."""
    text = str(value or "").lower()
    text = re.sub(r"^#\d+\s+\w+\s*[\u00b7:\-]\s*", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def parse_tags(value) -> set:
    """Exact tag tokens: 'python, webdev' -> {'python', 'webdev'} (never substrings)."""
    if isinstance(value, (list, tuple, set)):
        items = value
    else:
        items = re.split(r"[,\s]+", str(value or ""))
    return {str(t).strip().lower().lstrip("#") for t in items if str(t).strip()}


def normalize_tag_string(value) -> str:
    if isinstance(value, (list, tuple)):
        raw = value
    else:
        raw = re.split(r"[,\s]+", str(value or ""))
    seen = []
    for tag in raw:
        tag = str(tag).strip().lower().lstrip("#")
        if tag and tag not in seen:
            seen.append(tag)
    return ", ".join(seen)


def split_md_row(line: str) -> list:
    """Split one markdown table row, honouring escaped pipes and ending pipes."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells, current = [], []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def md_cell(value) -> str:
    return str("" if value is None else value).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def is_separator_row(cells: list) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells)


def parse_log() -> list:
    """Parse the first markdown table in log.md into rows of strings."""
    path = log_path()
    if not path.is_file():
        fail(f"Log not found: {path}. Run dev-learn.py init first.")
    text = path.read_text(encoding="utf-8")
    table_text = re.split(r"(?m)^## ", text, maxsplit=1)[0]
    lines = table_text.splitlines()
    header = None
    rows = []
    for index, line in enumerate(lines, start=1):
        if not line.strip().startswith("|"):
            continue
        cells = split_md_row(line)
        if is_separator_row(cells):
            continue
        if header is None:
            header = cells
            continue
        if len(cells) < len(header):
            cells = cells + [""] * (len(header) - len(cells))
        elif len(cells) > len(header):
            fail(
                f"log.md line {index} has {len(cells)} cells but the header has {len(header)}. "
                "Escape literal pipes as \\| or fix the row."
            )
        rows.append(normalize_row(dict(zip(header, cells))))
    if header is None:
        if not any(line.strip() for line in lines):
            return []
        fail(f"No markdown table found in {path}.")
    return rows


def normalize_row(row: dict) -> dict:
    out = {}
    for column in COLUMNS:
        value = row.get(column, "")
        out[column] = "" if value is None else str(value).strip()
    for key, value in row.items():
        if key not in out:
            out[key] = "" if value is None else str(value)
    return out


def read_log() -> list:
    """Public helper kept for callers that only need the parsed rows."""
    return parse_log()


def write_log(rows: list):
    """Regenerate log.md's post table from rows, keeping any ## sections after it."""
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = ""
    if path.is_file():
        old = path.read_text(encoding="utf-8")
        match = re.search(r"(?m)^## ", old)
        if match:
            suffix = old[match.start():]
    rows = [normalize_row(r) for r in rows]
    extras = sorted({key for row in rows for key in row if key not in COLUMNS})
    columns = COLUMNS + extras
    lines = [
        "# dev.to post log",
        "",
        "| " + " | ".join(columns) + " |",
        "|" + "|".join("------" for _ in columns) + "|",
    ]
    for row in rows:
        lines.append("| " + " | ".join(md_cell(row.get(column, "")) for column in columns) + " |")
    content = "\n".join(lines) + "\n"
    if suffix:
        content += "\n" + suffix
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- formula / tag matching


def resolve_formula_id(value, formulas: list):
    """Map '#9', '#9 Comparison', 'Comparison', 'comparison' -> '#9'; None if unknown.

    If a numeric ID carries a name that contradicts the catalog (e.g. the old
    "#12 Comparison" docs), the name wins when it matches exactly one formula.
    """
    text = str(value or "").strip()
    if not text or text.lower() in ("-", "none", "n/a"):
        return None
    ids = {f["id"]: f for f in formulas}
    match = re.match(r"^#?\s*(\d+)\b[\s.:\-\u2013\u2014]*(.*)$", text)
    number = f"#{match.group(1)}" if match else None
    rest = (match.group(2) if match else text).strip().strip("-:.\u2013\u2014 ").strip()
    if rest:
        low = rest.lower()
        exact = [f for f in formulas if f["name"].lower() == low]
        if exact:
            return exact[0]["id"]
        prefix = [f for f in formulas
                  if f["name"].lower().startswith(low) or low.startswith(f["name"].lower())]
        if len(prefix) == 1:
            return prefix[0]["id"]
        stop = {"the", "a", "an", "and", "or", "of", "in", "to", "with", "for"}
        wanted = set(re.findall(r"[a-z0-9]+", low)) - stop
        if wanted:
            scored = []
            for formula in formulas:
                have = set(re.findall(r"[a-z0-9]+", formula["name"].lower())) - stop
                scored.append((len(wanted & have), formula["id"]))
            best = max((score for score, _ in scored), default=0)
            top = [fid for score, fid in scored if score == best and score > 0]
            if best > 0 and len(top) == 1:
                return top[0]
        return None
    return number if number in ids else None


def infer_formula(title: str, formulas: list):
    """Conservative title -> formula ID guess for imported posts; None when unsure."""
    text = str(title or "").strip()
    if not text:
        return None
    ids = {f["id"] for f in formulas}
    low = text.lower()

    def pick(fid):
        return fid if fid in ids else None

    if low.endswith("?"):
        return pick("#6")
    if re.search(r"\bvs\.?\b|\bversus\b", low):
        return pick("#9")
    if re.match(r"^(introducing|meet)\b", low):
        return pick("#8")
    if re.match(r"^how to\b|^how i\b", low):
        if re.search(r"\broadmap\b|\bguide\b|\blearn\b", low):
            return pick("#7")
        return pick("#2")
    if re.match(r"^\d+\s+[\w'-]+(?:\s+[\w'-]+){0,4}\s+(?:every|ways|tips|tools|things|steps|mistakes|lessons|reasons)\b", low):
        return pick("#1")
    if re.search(r"\bmistakes?\b|\bwasted\b", low):
        return pick("#3")
    if re.search(r"used to take|now takes", low):
        return pick("#10")
    if re.search(r"\b(?:19|20)\d\d\b", low):
        return pick("#11")
    if low.startswith("why "):
        return pick("#5")
    if low.startswith("i ") or low.startswith("my "):
        return pick("#4")
    return None


def canonical_formula_cell(value, formulas: list = None) -> str:
    formulas = formulas if formulas is not None else formulas_config().get("formulas", [])
    resolved = resolve_formula_id(value, formulas)
    return resolved if resolved else str(value or "").strip()


# --------------------------------------------------------------------------- sqlite state

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS posts (
    key TEXT PRIMARY KEY,
    date TEXT DEFAULT '', title TEXT DEFAULT '', formula_id TEXT DEFAULT '', tags TEXT DEFAULT '',
    cover TEXT DEFAULT '', canonical TEXT DEFAULT '', series TEXT DEFAULT '', published TEXT DEFAULT '',
    views TEXT DEFAULT '', reactions TEXT DEFAULT '', comments TEXT DEFAULT '',
    followers_at_publish TEXT DEFAULT '', engagement_rate TEXT DEFAULT '',
    comment_ratio TEXT DEFAULT '', reach_multiple TEXT DEFAULT '',
    human_score TEXT DEFAULT '', audit_rank TEXT DEFAULT '', "first line" TEXT DEFAULT '',
    extra TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS metrics_history (
    post_key TEXT, fetched_at TEXT, views INTEGER, reactions INTEGER, comments INTEGER,
    followers_at_publish INTEGER, engagement_rate TEXT, comment_ratio TEXT, reach_multiple TEXT
);
CREATE TABLE IF NOT EXISTS followers (date TEXT PRIMARY KEY, followers INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS formula_state (
    id TEXT PRIMARY KEY, weight REAL NOT NULL DEFAULT 1.0, uses INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0, learned_at TEXT
);
CREATE TABLE IF NOT EXISTS tag_state (
    tag TEXT PRIMARY KEY, grp TEXT NOT NULL DEFAULT 'broad', weight REAL NOT NULL DEFAULT 1.0,
    uses INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0, learned_at TEXT
);
CREATE TABLE IF NOT EXISTS rubric_state (
    id TEXT PRIMARY KEY, weight REAL NOT NULL DEFAULT 1.0, fixes INTEGER NOT NULL DEFAULT 0,
    skips INTEGER NOT NULL DEFAULT 0, learned_at TEXT
);
CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT, computed_at TEXT, kind TEXT, tactic TEXT,
    uses INTEGER, wins INTEGER, mean_rate REAL, baseline REAL, shrunk_rate REAL,
    weight REAL, verdict TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, post_key TEXT,
    target TEXT DEFAULT '', note TEXT DEFAULT '', created_at TEXT
);
"""


def meta_get(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn, key: str, value):
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))


def connect():
    home = devto_home()
    home.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path()))
    conn.row_factory = sqlite3.Row
    ensure_schema(conn)
    return conn


def ensure_schema(conn):
    conn.executescript(DDL)
    version = meta_get(conn, "schema_version")
    if version is None:
        meta_set(conn, "schema_version", SCHEMA_VERSION)
    else:
        try:
            current = int(str(version))
        except ValueError:
            current = 0
        if current > int(SCHEMA_VERSION):
            fail(f"devto.db schema {version} is newer than this dev-learn ({SCHEMA_VERSION}). Update the skill.")
        if current < int(SCHEMA_VERSION):
            meta_set(conn, "schema_version", SCHEMA_VERSION)
    seed_state(conn)
    import_legacy_followers(conn)
    conn.commit()


def seed_state(conn):
    """Seed weight tables from the installed JSON files (captures legacy learned values)."""
    formulas = formulas_config().get("formulas", [])
    for formula in formulas:
        conn.execute(
            "INSERT OR IGNORE INTO formula_state (id, weight, uses, wins, learned_at) VALUES (?, ?, ?, ?, ?)",
            (formula["id"], float(formula.get("weight", 1.0)), int(formula.get("uses", 0)),
             int(formula.get("wins", 0)), formula.get("learned_at")),
        )
    tags = tags_config()
    for group in ("broad", "niche"):
        for entry in tags.get(group, []):
            conn.execute(
                "INSERT OR IGNORE INTO tag_state (tag, grp, weight, uses, wins, learned_at) VALUES (?, ?, ?, ?, ?, ?)",
                (entry["tag"], group, float(entry.get("weight", 1.0)), int(entry.get("uses", 0)),
                 int(entry.get("wins", 0)), entry.get("learned_at")),
            )
    for item in rubric_config().get("items", []):
        conn.execute(
            "INSERT OR IGNORE INTO rubric_state (id, weight, fixes, skips, learned_at) VALUES (?, ?, ?, ?, ?)",
            (item["id"], float(item.get("weight", 1.0)), int(item.get("fixes", 0)),
             int(item.get("skips", 0)), item.get("learned_at")),
        )


def read_followers_csv() -> list:
    path = followers_path()
    if not path.is_file():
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


def import_legacy_followers(conn):
    if conn.execute("SELECT COUNT(*) FROM followers").fetchone()[0]:
        return
    for day, count in read_followers_csv():
        conn.execute("INSERT OR IGNORE INTO followers (date, followers) VALUES (?, ?)", (day, count))


def mirror_followers_csv(conn):
    rows = conn.execute("SELECT date, followers FROM followers ORDER BY date").fetchall()
    path = followers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("date,followers\n" + "".join(f"{r[0]},{r[1]}\n" for r in rows), encoding="utf-8")


def post_id(row: dict) -> str:
    canonical = str(row.get("canonical", "")).strip()
    if canonical.lower() in ("-", "none", "n/a"):
        canonical = ""
    identity = canonical or [row.get("date", ""), row.get("title", "")]
    identity = json.dumps(identity, ensure_ascii=False)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def db_posts(conn) -> list:
    rows = []
    for record in conn.execute("SELECT * FROM posts ORDER BY rowid"):
        data = {key: record[key] for key in record.keys() if key not in ("key", "extra")}
        try:
            extra = json.loads(record["extra"] or "{}")
        except ValueError:
            extra = {}
        for key, value in extra.items():
            if key not in data:
                data[key] = value
        rows.append(normalize_row(data))
    return rows


def replace_db_posts(conn, rows: list):
    conn.execute("DELETE FROM posts")
    seen = {}
    for row in rows:
        base = post_id(row)
        seen[base] = seen.get(base, 0) + 1
        key = base if seen[base] == 1 else f"{base}#{seen[base]}"
        extra = {k: v for k, v in row.items() if k not in COLUMNS}
        values = [row.get(column, "") for column in COLUMNS]
        placeholders = ", ".join("?" for _ in range(len(COLUMNS) + 2))
        columns_sql = ", ".join('"first line"' if c == "first line" else c for c in COLUMNS)
        conn.execute(
            f"INSERT OR REPLACE INTO posts (key, extra, {columns_sql}) VALUES ({placeholders})",
            [key, json.dumps(extra, ensure_ascii=False)] + values,
        )
    conn.commit()


def sync_posts(conn) -> list:
    """Make the DB posts table mirror log.md (the human/agent editable surface)."""
    if log_path().is_file():
        rows = parse_log()
        replace_db_posts(conn, rows)
        return rows
    rows = db_posts(conn)
    if rows:
        write_log(rows)
    return rows


def save_posts(conn, rows: list) -> list:
    formulas = formulas_config().get("formulas", [])
    normalized = []
    for row in rows:
        row = normalize_row(row)
        if row.get("formula_id"):
            row["formula_id"] = canonical_formula_cell(row["formula_id"], formulas)
        normalized.append(row)
    replace_db_posts(conn, normalized)
    write_log(normalized)
    return normalized


def record_history(conn, pairs: list):
    stamp = now_iso()
    for row, metrics in pairs:
        conn.execute(
            "INSERT INTO metrics_history (post_key, fetched_at, views, reactions, comments, "
            "followers_at_publish, engagement_rate, comment_ratio, reach_multiple) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (post_id(row), stamp, int(metrics.get("views") or 0), int(metrics.get("reactions") or 0),
             int(metrics.get("comments") or 0), int(metrics.get("followers_at_publish") or row.get("followers_at_publish") or 0),
             metrics.get("engagement_rate", ""), metrics.get("comment_ratio", ""), metrics.get("reach_multiple", "")),
        )
    conn.commit()


# --------------------------------------------------------------------------- dev.to API


def api_get(path: str, params=None, required: bool = True, retries: int = 0):
    """GET a dev.to API path. Returns None instead of exiting when not required.

    Retries HTTP 429 up to RATE_LIMIT_RETRIES times, honouring Retry-After, so a
    long fetch does not lose the rows it already collected.
    """
    key = api_key()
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


def find_article(row: dict, articles: list):
    """Match a log row to an API article by canonical URL, then by title."""
    canonical = str(row.get("canonical", "")).strip().rstrip("/")
    if canonical and canonical.lower() not in ("-", "none"):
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
    """Stored snapshot; else recover it from the stored reach; else today's count."""
    stored = str(row.get("followers_at_publish", "") or "").strip()
    if stored.isdigit():
        return int(stored)
    reach = str(row.get("reach_multiple", "") or "").strip().rstrip("x")
    try:
        recovered = round(views / float(reach))
    except (ValueError, ZeroDivisionError):
        return followers
    return recovered if recovered <= followers else followers


def apply_metrics_to_row(row: dict, metrics: dict) -> dict:
    """Fill blank cells; refresh API-owned raw counts and reach every time."""
    for column, value in metrics.items():
        current = str(row.get(column, "") or "").strip()
        if column in REFRESHABLE or not current or current == "-":
            row[column] = str(value)
    return row


def record_followers(count: int, apply: bool):
    """One row per UTC day; a second fetch the same day replaces that row."""
    day = datetime.now(timezone.utc).date().isoformat()
    if not apply:
        print(f"  (dry-run) would record followers {count} for {day} in {followers_path()}")
        return
    with closing(connect()) as conn:
        conn.execute("INSERT OR REPLACE INTO followers (date, followers) VALUES (?, ?)", (day, count))
        conn.commit()
        mirror_followers_csv(conn)
    print(f"  followers {count} recorded in {followers_path()} ({day})")


def read_followers() -> list:
    with closing(connect()) as conn:
        return [(r[0], int(r[1])) for r in conn.execute("SELECT date, followers FROM followers ORDER BY date")]


def fetch(apply: bool):
    if not api_key():
        fail("DEVTO_API_KEY is not set. Create one at https://dev.to/settings/extensions, "
             "set it in your environment or ~/.claude/devto/.env, then rerun.")
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        if not rows:
            fail(f"No posts in {log_path()}. Run /dev-post, or dev-learn.py import --apply first.")

        print("Fetching published articles from dev.to...")
        articles = api_get("/articles/me/published", {"per_page": 1000})
        if not isinstance(articles, list) or not articles:
            fail("No published articles returned. Check DEVTO_API_KEY and that you have published posts.")

        followers = 0
        me = api_get("/users/me", required=False) or {}
        if isinstance(me, dict):
            followers = int(me.get("followers_count") or 0)
        if followers:
            print(f"followers: {followers} (fallback for reach_multiple)")
            day = datetime.now(timezone.utc).date().isoformat()
            if apply:
                conn.execute("INSERT OR REPLACE INTO followers (date, followers) VALUES (?, ?)", (day, followers))
                conn.commit()
                mirror_followers_csv(conn)
                print(f"  followers {followers} recorded in {followers_path()} ({day})")
            else:
                print(f"  (dry-run) would record followers {followers} for {day} in {followers_path()}")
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
            apply_metrics_to_row(row, metrics)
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
            print(f"{len(orphans)} published article(s) with no log row - add them with 'dev-learn.py import --apply':")
            for article in orphans:
                print(f"  + {article.get('title')}")
        if not updates:
            print("Nothing to update.")
            return
        if apply:
            save_posts(conn, rows)
            record_history(conn, [(rows[i], updates[i]) for i in updates])
            print(f"  updated {log_path()}")
        else:
            print(f"  (dry-run) would update {log_path()}")


# --------------------------------------------------------------------------- import


def article_to_row(article: dict, formulas: list) -> dict:
    published = str(article.get("published_at") or article.get("published_timestamp") or article.get("created_at") or "")
    tag_list = article.get("tag_list")
    if isinstance(tag_list, list):
        tags = ", ".join(str(t) for t in tag_list)
    else:
        tags = str(article.get("tags") or "")
    canonical = str(article.get("canonical_url") or "").strip()
    url = str(article.get("url") or "").strip()
    if canonical.rstrip("/") == url.rstrip("/"):
        canonical = ""  # native dev.to post; canonical column tracks the canonical source
    series = article.get("series")
    if isinstance(series, dict):
        series = series.get("name") or ""
    row = normalize_row({
        "date": published[:10],
        "title": str(article.get("title") or "").strip(),
        "formula_id": infer_formula(article.get("title", ""), formulas) or "",
        "tags": normalize_tag_string(tags),
        "cover": str(article.get("cover_image") or "-"),
        "canonical": canonical or "-",
        "series": str(series or "-"),
        "published": "yes",
    })
    return row


def import_articles(apply: bool, as_json: bool = False):
    if not api_key():
        fail("DEVTO_API_KEY is not set. Create one at https://dev.to/settings/extensions, "
             "set it in your environment or ~/.claude/devto/.env, then rerun.")
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        if not as_json:
            print("Fetching published articles from dev.to...")
        articles = api_get("/articles/me/published", {"per_page": 1000})
        if not isinstance(articles, list) or not articles:
            fail("No published articles returned. Check DEVTO_API_KEY and that you have published posts.")
        matched_ids = set()
        for row in rows:
            article = find_article(row, articles)
            if article:
                matched_ids.add(article.get("id"))
        formulas = formulas_config().get("formulas", [])
        new_rows = [article_to_row(a, formulas) for a in articles if a.get("id") not in matched_ids]
        result = {
            "added": len(new_rows) if apply else 0,
            "would_add": len(new_rows),
            "already_logged": len(matched_ids),
            "rows": [{"date": r["date"], "title": r["title"], "formula_id": r["formula_id"],
                      "tags": r["tags"]} for r in new_rows],
            "applied": apply,
        }
        if as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
            if apply and new_rows:
                save_posts(conn, rows + new_rows)
            return
        if not new_rows:
            print(f"Log is up to date: all {len(matched_ids)} published article(s) already have a row.")
            return
        print(f"{len(new_rows)} published article(s) not in log.md yet:")
        for row in new_rows:
            formula = row["formula_id"] or "formula?"
            print(f"  + {row['date']}  {row['title']}  [{formula}]  {row['tags'] or '-'}")
        if not apply:
            print(f"(dry-run) add {len(new_rows)} row(s) with: dev-learn.py import --apply")
            return
        save_posts(conn, rows + new_rows)
        print(f"Added {len(new_rows)} post(s) to {log_path()}.")
        print("Next: dev-learn.py fetch --apply   # fill views, reactions and comments")
        print("Then set formula_id on any row still showing [formula?].")


# --------------------------------------------------------------------------- learning model


def parse_date(value):
    text = str(value or "").strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def recency_weights(audited: list) -> list:
    """Half-life decay relative to the newest post date, so tests never depend on today."""
    dates = [parse_date(r.get("date") or r.get("published") or "") for r in audited]
    valid = [d for d in dates if d is not None]
    if not valid:
        return [1.0] * len(audited)
    newest = max(valid)
    weights = []
    for day in dates:
        if day is None:
            weights.append(1.0)
        else:
            weights.append(0.5 ** (max(0, (newest - day).days) / HALF_LIFE_DAYS))
    return weights


def weighted_mean(pairs: list) -> float:
    pairs = [(rate, weight) for rate, weight in pairs if weight > 0]
    total = sum(weight for _, weight in pairs)
    if not total:
        return 0.0
    return sum(rate * weight for rate, weight in pairs) / total


def tactic_stats(entries: list, baseline: float) -> dict:
    """entries: [(rate, recency_weight)] for the posts using one tactic."""
    uses = len(entries)
    if not uses:
        return {"uses": 0, "wins": 0, "mean_rate": 0.0, "shrunk_rate": 0.0, "verdict": "unused"}
    mean = weighted_mean(entries)
    wins = sum(1 for rate, _ in entries if rate >= baseline)
    weight_sum = sum(weight for _, weight in entries)
    if baseline > 0:
        shrunk = (weight_sum * mean + SHRINK_K * baseline) / (weight_sum + SHRINK_K)
    else:
        shrunk = mean
    if uses < MIN_TACTIC_USES:
        verdict = "insufficient"
    elif shrunk >= baseline * PROMOTE_RATIO:
        verdict = "promote"
    elif shrunk <= baseline * DEMOTE_RATIO:
        verdict = "demote"
    else:
        verdict = "hold"
    return {
        "uses": uses, "wins": wins, "mean_rate": round(mean, 4),
        "shrunk_rate": round(shrunk, 4), "verdict": verdict,
    }


def weight_for(stats: dict, previous: float, gate_open: bool) -> float:
    if not gate_open:
        return previous
    if stats["verdict"] == "promote":
        return WEIGHT_PROMOTE
    if stats["verdict"] == "demote":
        return WEIGHT_DEMOTE
    if stats["verdict"] == "hold":
        return WEIGHT_HOLD
    return previous  # insufficient evidence: keep the prior


def _truthy(value) -> bool:
    return str(value or "").strip().lower() not in ("", "-", "none", "n/a", "no", "false", "0")


def compute_learning(rows: list, conn) -> dict:
    audited = audited_rows(rows)
    n = len(audited)
    cfg_f = formulas_config()
    cfg_t = tags_config()
    cfg_r = rubric_config()
    min_sample = int(cfg_f.get("min_sample") or cfg_t.get("min_sample") or MIN_SAMPLE)
    gate = n >= min_sample

    rates = [to_pct(r["engagement_rate"]) for r in audited]
    rweights = recency_weights(audited)
    entries = list(zip(rates, rweights))
    baseline = weighted_mean(entries) if n else 0.0
    stamp = now_iso()

    catalog = cfg_f.get("formulas", [])
    fstate = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM formula_state")}
    unrecognized = {}
    resolved_formulas = []
    for row in audited:
        raw = row.get("formula_id", "")
        fid = resolve_formula_id(raw, catalog)
        if fid is None and str(raw).strip() not in ("", "-"):
            key = str(raw).strip()
            unrecognized[key] = unrecognized.get(key, 0) + 1
        resolved_formulas.append(fid)

    formulas_out = []
    for formula in catalog:
        fid = formula["id"]
        state = fstate.get(fid, {"weight": formula.get("weight", 1.0), "uses": 0, "wins": 0,
                                 "learned_at": formula.get("learned_at")})
        previous = float(state.get("weight", 1.0))
        if gate:
            matched = [entry for entry, row_id in zip(entries, resolved_formulas) if row_id == fid]
            stats = tactic_stats(matched, baseline)
            weight = weight_for(stats, previous, True)
            verdict = stats["verdict"]
        else:
            stats = tactic_stats([], baseline)
            weight = previous
            verdict = "locked"
        formulas_out.append({
            "id": fid, "name": formula.get("name", ""), "weight": round(weight, 2),
            "previous_weight": round(previous, 2), "uses": stats["uses"], "wins": stats["wins"],
            "mean_rate": round(stats["mean_rate"], 2), "shrunk_rate": round(stats["shrunk_rate"], 2),
            "verdict": verdict,
        })

    catalog_tags = ([(e["tag"], "broad") for e in cfg_t.get("broad", [])] +
                    [(e["tag"], "niche") for e in cfg_t.get("niche", [])])
    tstate = {r["tag"]: dict(r) for r in conn.execute("SELECT * FROM tag_state")}
    row_tags = [parse_tags(row.get("tags", "")) for row in audited]
    tags_out = []
    for tag, group in catalog_tags:
        state = tstate.get(tag, {"weight": 1.0, "uses": 0, "wins": 0, "learned_at": None})
        previous = float(state.get("weight", 1.0))
        if gate:
            matched = [entry for entry, tokens in zip(entries, row_tags) if tag in tokens]
            stats = tactic_stats(matched, baseline)
            weight = weight_for(stats, previous, True)
            verdict = stats["verdict"]
        else:
            stats = tactic_stats([], baseline)
            weight = previous
            verdict = "locked"
        tags_out.append({
            "tag": tag, "group": group, "weight": round(weight, 2),
            "previous_weight": round(previous, 2), "uses": stats["uses"], "wins": stats["wins"],
            "mean_rate": round(stats["mean_rate"], 2), "shrunk_rate": round(stats["shrunk_rate"], 2),
            "verdict": verdict,
        })

    # Rubric: count profile fixes/skips recorded through log-event.
    rstate = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM rubric_state")}
    event_counts = {}
    for event in conn.execute("SELECT target, note FROM events WHERE kind = 'profile'"):
        target = (event["target"] or "").strip().lower()
        note = (event["note"] or "").strip().lower()
        bucket = event_counts.setdefault(target, {"fixes": 0, "skips": 0})
        if note.startswith("fix"):
            bucket["fixes"] += 1
        elif note.startswith("skip"):
            bucket["skips"] += 1
    rubric_out = []
    for item in cfg_r.get("items", []):
        state = rstate.get(item["id"], {})
        rubric_out.append({
            "id": item["id"], "points": item.get("points", 0),
            "weight": round(float(state.get("weight", item.get("weight", 1.0))), 2),
            "fixes": event_counts.get(item["id"], {}).get("fixes", 0),
            "skips": event_counts.get(item["id"], {}).get("skips", 0),
        })

    # Descriptive levers that do not change weights: report both sides honestly.
    levers_out = []
    for label, column in (("cover", "cover"), ("canonical", "canonical"),
                          ("series", "series"), ("human_score", "human_score")):
        present = [entry for entry, row in zip(entries, audited) if _truthy(row.get(column))]
        absent = [entry for entry, row in zip(entries, audited) if not _truthy(row.get(column))]
        if not present and not absent:
            continue
        reading = "insufficient"
        if gate and len(present) >= MIN_TACTIC_USES and len(absent) >= MIN_TACTIC_USES:
            p_mean = weighted_mean(present)
            a_mean = weighted_mean(absent)
            if a_mean > 0 and p_mean >= a_mean * PROMOTE_RATIO:
                reading = "present higher"
            elif p_mean > 0 and a_mean >= p_mean * PROMOTE_RATIO:
                reading = "absent higher"
            else:
                reading = "no clear difference"
        levers_out.append({
            "lever": label,
            "present": {"uses": len(present), "mean_rate": round(weighted_mean(present), 2)},
            "absent": {"uses": len(absent), "mean_rate": round(weighted_mean(absent), 2)},
            "reading": reading,
        })

    return {
        "generated_at": stamp,
        "n_audited": n,
        "min_sample": min_sample,
        "gate_open": gate,
        "baseline": round(baseline, 4),
        "formula_min_uses": MIN_TACTIC_USES,
        "shrink_k": SHRINK_K,
        "half_life_days": HALF_LIFE_DAYS,
        "formulas": formulas_out,
        "tags": tags_out,
        "rubric": rubric_out,
        "levers": levers_out,
        "unrecognized_formulas": unrecognized,
        "applied": False,
    }


def build_weights_doc(result: dict) -> dict:
    cfg_t = tags_config()
    cfg_r = rubric_config()
    return {
        "schema": int(SCHEMA_VERSION),
        "generated_at": result["generated_at"],
        "n_audited": result["n_audited"],
        "min_sample": result["min_sample"],
        "gate_open": result["gate_open"],
        "baseline": round(result["baseline"], 4),
        "formula_min_uses": result["formula_min_uses"],
        "formulas": [
            {key: f[key] for key in ("id", "name", "weight", "uses", "wins", "verdict",
                                     "mean_rate", "shrunk_rate")}
            for f in result["formulas"]
        ],
        "tags": {
            "broad": [{k: t[k] for k in ("tag", "weight", "uses", "wins", "verdict")}
                      for t in result["tags"] if t["group"] == "broad"],
            "niche": [{k: t[k] for k in ("tag", "weight", "uses", "wins", "verdict")}
                      for t in result["tags"] if t["group"] == "niche"],
            "max": cfg_t.get("max", 4),
        },
        "rubric": {
            "items": result["rubric"],
            "total": cfg_r.get("total", 100),
        },
        "unrecognized_formulas": result["unrecognized_formulas"],
    }


def write_weights_file(result: dict):
    path = weights_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_weights_doc(result), indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return path


def apply_learning(conn, result: dict):
    stamp = result["generated_at"]
    if result["gate_open"]:
        for formula in result["formulas"]:
            if formula["verdict"] in ("promote", "hold", "demote"):
                conn.execute(
                    "UPDATE formula_state SET weight = ?, uses = ?, wins = ?, learned_at = ? WHERE id = ?",
                    (formula["weight"], formula["uses"], formula["wins"], stamp, formula["id"]),
                )
            else:
                conn.execute("UPDATE formula_state SET uses = ?, wins = ? WHERE id = ?",
                             (formula["uses"], formula["wins"], formula["id"]))
        for tag in result["tags"]:
            if tag["verdict"] in ("promote", "hold", "demote"):
                conn.execute(
                    "UPDATE tag_state SET weight = ?, uses = ?, wins = ?, learned_at = ? WHERE tag = ?",
                    (tag["weight"], tag["uses"], tag["wins"], stamp, tag["tag"]),
                )
            else:
                conn.execute("UPDATE tag_state SET uses = ?, wins = ? WHERE tag = ?",
                             (tag["uses"], tag["wins"], tag["tag"]))
    for item in result["rubric"]:
        conn.execute(
            "UPDATE rubric_state SET fixes = ?, skips = ?, "
            "learned_at = CASE WHEN ? > 0 THEN ? ELSE learned_at END WHERE id = ?",
            (item["fixes"], item["skips"], item["fixes"] + item["skips"], stamp, item["id"]),
        )
    conn.execute("DELETE FROM evidence")
    for formula in result["formulas"]:
        if not result["gate_open"]:
            break
        conn.execute(
            "INSERT INTO evidence (computed_at, kind, tactic, uses, wins, mean_rate, baseline, "
            "shrunk_rate, weight, verdict) VALUES (?, 'formula', ?, ?, ?, ?, ?, ?, ?, ?)",
            (stamp, formula["id"], formula["uses"], formula["wins"], formula["mean_rate"],
             result["baseline"], formula["shrunk_rate"], formula["weight"], formula["verdict"]),
        )
    if result["gate_open"]:
        for tag in result["tags"]:
            conn.execute(
                "INSERT INTO evidence (computed_at, kind, tactic, uses, wins, mean_rate, baseline, "
                "shrunk_rate, weight, verdict) VALUES (?, 'tag', ?, ?, ?, ?, ?, ?, ?, ?)",
                (stamp, tag["tag"], tag["uses"], tag["wins"], tag["mean_rate"],
                 result["baseline"], tag["shrunk_rate"], tag["weight"], tag["verdict"]),
            )
        for lever in result["levers"]:
            conn.execute(
                "INSERT INTO evidence (computed_at, kind, tactic, uses, wins, mean_rate, baseline, "
                "shrunk_rate, weight, verdict) VALUES (?, 'lever', ?, ?, NULL, ?, ?, NULL, NULL, ?)",
                (stamp, lever["lever"], lever["present"]["uses"], lever["present"]["mean_rate"],
                 result["baseline"], lever["reading"]),
            )
    meta_set(conn, "last_audit", stamp)
    conn.commit()
    write_weights_file(result)
    result["applied"] = True


def format_learning_text(result: dict, title: str = "dev-to learning audit") -> str:
    lines = [f"=== {title} ==="]
    lines.append(f"Audited posts: {result['n_audited']} (need {result['min_sample']})  "
                 f"baseline mean: {result['baseline']:.2f}%")
    if not result["gate_open"]:
        lines.append(f"Gate closed: {result['min_sample'] - result['n_audited']} more audited post(s) "
                     f"needed before any weight moves. Weights stay at their current values.")
    else:
        lines.append(f"Model: min {result['formula_min_uses']} uses per tactic, shrink k={result['shrink_k']:g}, "
                     f"recency half-life {result['half_life_days']:g}d, promote >= {PROMOTE_RATIO}x baseline, "
                     f"demote <= {DEMOTE_RATIO}x, weights 1.1 / 1.0 / 0.9.")
    lines.append("")
    lines.append("Formulas:")
    for formula in result["formulas"]:
        change = ""
        if formula["verdict"] in ("promote", "hold", "demote") and formula["weight"] != formula["previous_weight"]:
            change = f"  ({formula['previous_weight']:.2f} -> {formula['weight']:.2f})"
        lines.append(
            f"  {formula['id']:<4} {formula['name']:<22} weight {formula['weight']:.2f}{change}  "
            f"uses {formula['uses']:<2} wins {formula['wins']:<2} mean {formula['mean_rate']:.2f}%  "
            f"shrunk {formula['shrunk_rate']:.2f}%  {formula['verdict'].upper()}"
        )
    if result["unrecognized_formulas"]:
        bad = ", ".join(f"{k!r} x{v}" for k, v in result["unrecognized_formulas"].items())
        lines.append(f"  unrecognized formula_id values (ignored): {bad}")
    lines.append("")
    lines.append("Tags:")
    for tag in result["tags"]:
        if tag["verdict"] in ("locked", "unused", "insufficient") and tag["uses"] == 0:
            continue
        lines.append(
            f"  {tag['group']:<5} {tag['tag']:<16} weight {tag['weight']:.2f}  "
            f"uses {tag['uses']:<2} wins {tag['wins']:<2} mean {tag['mean_rate']:.2f}%  {tag['verdict'].upper()}"
        )
    if not any(t["uses"] for t in result["tags"]):
        lines.append("  no catalog tag has audited evidence yet (exact tag tokens only)")
    lines.append("")
    if result["levers"]:
        lines.append("Levers (descriptive, never auto-reweighted):")
        for lever in result["levers"]:
            p, a = lever["present"], lever["absent"]
            lines.append(
                f"  {lever['lever']:<11} present {p['mean_rate']:.2f}% (n={p['uses']}) vs "
                f"absent {a['mean_rate']:.2f}% (n={a['uses']})  {lever['reading']}"
            )
        lines.append("")
    if result["rubric"] and any(i["fixes"] or i["skips"] for i in result["rubric"]):
        lines.append("Profile events (fixes/skips):")
        for item in result["rubric"]:
            if item["fixes"] or item["skips"]:
                lines.append(f"  {item['id']:<22} fixes {item['fixes']}  skips {item['skips']}")
        lines.append("")
    return "\n".join(lines).rstrip()


def run_audit(apply: bool, as_json: bool):
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        result = compute_learning(rows, conn)
        if apply:
            apply_learning(conn, result)
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return result
    title = "dev-to learning audit" if apply else "dev-to learning audit (dry-run)"
    print(format_learning_text(result, title))
    if apply:
        print(f"\nApplied weights to {weights_path()}; log.md and the skill JSON defaults are untouched.")
    else:
        print("\nDry-run complete. Re-run with --apply to write weights.json and the evidence ledger.")
    return result


# --------------------------------------------------------------------------- report / init / doctor


def build_report(conn, rows: list) -> dict:
    snaps = [(r[0], int(r[1])) for r in conn.execute("SELECT date, followers FROM followers ORDER BY date")]
    audited = audited_rows(rows)
    rates = [to_pct(r["engagement_rate"]) for r in audited]
    result = compute_learning(rows, conn)
    events = [dict(r) for r in conn.execute("SELECT kind, post_key, target, note, created_at FROM events ORDER BY id")]
    return {
        "followers": [{"date": d, "followers": c} for d, c in snaps],
        "audited_posts": len(audited),
        "mean_engagement": round(sum(rates) / len(rates), 4) if rates else 0.0,
        "last_audit": meta_get(conn, "last_audit"),
        "learning": result,
        "events": events,
    }


def format_report_text(data: dict) -> str:
    lines = ["=== dev-to growth report ==="]
    snaps = data["followers"]
    if not snaps:
        lines.append(f"No follower snapshots yet in {followers_path()}. Run 'fetch --apply' once.")
    else:
        first, last = snaps[0], snaps[-1]
        lines.append(
            f"Followers: {first['followers']} on {first['date']} -> {last['followers']} on {last['date']} "
            f"({last['followers'] - first['followers']:+d})"
        )
        prev = None
        for snap in snaps:
            delta = f" ({snap['followers'] - prev:+d})" if prev is not None else ""
            lines.append(f"  {snap['date']}  {snap['followers']}{delta}")
            prev = snap["followers"]
    if data["audited_posts"]:
        lines.append(f"Audited posts: {data['audited_posts']}  Mean engagement: {data['mean_engagement']:.2f}%")
    else:
        lines.append("Audited posts: 0  (run fetch --apply and get some views first)")
    result = data["learning"]
    lines.append(f"Last audit applied: {data['last_audit'] or 'never'}")
    if result["gate_open"]:
        moved = [f for f in result["formulas"] if f["verdict"] in ("promote", "demote")]
        lines.append("Formula weights from the evidence:")
        if moved:
            for f in moved:
                lines.append(f"  {f['id']} {f['name']}: {f['weight']:.2f} "
                             f"({f['uses']} uses, {f['wins']} wins, {f['verdict']})")
        else:
            lines.append("  nothing outside the noise band yet")
        tag_moves = [t for t in result["tags"] if t["verdict"] in ("promote", "demote")]
        if tag_moves:
            lines.append("Tag weights from the evidence:")
            for t in tag_moves:
                lines.append(f"  #{t['tag']}: {t['weight']:.2f} ({t['uses']} uses, {t['wins']} wins, {t['verdict']})")
    else:
        lines.append(f"Weights: gate closed ({result['n_audited']}/{result['min_sample']} audited posts).")
    if data["events"]:
        lines.append(f"Logged events: {len(data['events'])}")
        for event in data["events"][-5:]:
            target = f" {event['target']}" if event["target"] else ""
            note = f" - {event['note']}" if event["note"] else ""
            lines.append(f"  {event['kind']}{target}{note}")
    return "\n".join(lines)


def report(write: bool = False, as_json: bool = False):
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        data = build_report(conn, rows)
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        text = format_report_text(data)
        print(text)
        if write:
            report_path().write_text(text + "\n", encoding="utf-8")
            print(f"\nWrote {report_path()}")


def demo_data():
    today = datetime.now(timezone.utc).date()
    specs = [
        (42, "I cut proposal time from 5 hours to 20 minutes with one script", "#10", "python, productivity, webdev", 1800, 240, 0, 9.3, 86),
        (39, "A $12,000 proposal writer vs a weekend and a template", "#9", "webdev, productivity, career", 1200, 150, 16, 13.8, 84),
        (36, "Why I stopped charging clients for formatting hours", "#9", "career, webdev, productivity", 980, 140, 13, 15.6, 82),
        (33, "For two years I charged clients for hours I wasted formatting", "#3", "career, productivity, freelance", 1100, 140, 18, 14.4, 88),
        (30, "How to automate proposals with one script", "#2", "python, tutorial, webdev", 1600, 110, 6, 7.3, 79),
        (27, "10 JavaScript projects in 10 hours", "#1", "javascript, beginners, webdev", 4200, 120, 4, 3.0, 88),
        (24, "7 tools every developer needs in 2026", "#1", "tools, webdev, beginners", 5100, 90, 2, 1.8, 80),
        (21, "5 ways to automate proposals without hiring a VA", "#1", "productivity, tools, webdev", 2600, 70, 3, 2.8, 83),
        (18, "Is live coding still fun?", "#6", "discuss, webdev, watercooler", 900, 60, 22, 9.1, 85),
        (15, "Mistakes I made building a proposal generator", "#3", "python, career, webdev", 1500, 160, 15, 11.7, 87),
        (12, "Introducing my tiny proposal CLI", "#8", "showdev, opensource, python", 1300, 100, 8, 8.3, 81),
        (9, "My 2026 in review", "#11", "career, webdev, productivity", 700, 30, 1, 4.4, 78),
        (6, "A weekend script vs a $500 tool: which won?", "#9", "webdev, productivity, tools", 1400, 200, 20, 15.7, 85),
    ]
    rows = []
    for days_ago, title, formula, tags, views, reactions, comments, rate, human in specs:
        day = (today - timedelta(days=days_ago)).isoformat()
        followers = 180
        rows.append(normalize_row({
            "date": day, "title": title, "formula_id": formula, "tags": tags,
            "cover": "https://example.com/cover.png" if days_ago not in (42, 27) else "-",
            "canonical": "https://example.com/blog/post" if formula == "#9" else "-",
            "series": "proposal-automation" if formula in ("#10", "#2") else "-",
            "published": "yes", "views": views, "reactions": reactions, "comments": comments,
            "followers_at_publish": followers,
            "engagement_rate": f"{rate:.1f}%",
            "comment_ratio": f"{comments / reactions * 100:.1f}%" if reactions else "0.0%",
            "reach_multiple": f"{views / followers:.1f}x",
            "human_score": human, "audit_rank": "", "first line": "",
        }))
    snaps = [
        ((today - timedelta(days=28)).isoformat(), 160),
        ((today - timedelta(days=14)).isoformat(), 178),
        (today.isoformat(), 195),
    ]
    return rows, snaps


def init_cmd(demo: bool = False, import_flag: bool = False):
    load_env()
    home = devto_home()
    home.mkdir(parents=True, exist_ok=True)
    print(f"dev.to home: {home}")
    print(f"python: {sys.version.split()[0]}")
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        if not log_path().is_file():
            write_log(rows)
        demo_added = 0
        if demo and not rows:
            rows, snaps = demo_data()
            rows = save_posts(conn, rows)
            for day, count in snaps:
                conn.execute("INSERT OR REPLACE INTO followers (date, followers) VALUES (?, ?)", (day, count))
            conn.commit()
            mirror_followers_csv(conn)
            demo_added = len(rows)
            print(f"Loaded {demo_added} demo posts and {len(snaps)} follower snapshots.")
        result = compute_learning(rows, conn)
        if demo_added:
            apply_learning(conn, result)
            print(format_learning_text(result, "demo learning audit"))
        else:
            write_weights_file(result)
        print(f"log: {log_path()} ({len(rows)} post(s))")
        print(f"weights: {weights_path()}")
        print(f"database: {db_path()} (schema {SCHEMA_VERSION})")
        print(f"API key: {'present' if api_key() else 'missing (set DEVTO_API_KEY in the environment or in ' + str(home / '.env') + ')'}")
        if sync_issues := missing_siblings():
            print("optional sibling skills not found: " + ", ".join(sync_issues))
    if import_flag:
        import_articles(apply=True)
    print("Next steps:")
    print(f"  python3 <skills>/dev-learn/dev-learn.py import --apply   # add existing published posts")
    print(f"  python3 <skills>/dev-learn/dev-learn.py fetch --apply    # fill metrics from dev.to")
    print(f"  python3 <skills>/dev-learn/dev-learn.py audit            # dry-run; add --apply to write weights")
    print(f"  python3 <skills>/dev-learn/dev-learn.py report           # growth readout")


def missing_siblings() -> list:
    missing = []
    for kind in ("formulas", "tags", "rubric", "slop"):
        if not config_path(kind).is_file():
            missing.append(kind)
    return missing


def doctor_cmd(online: bool = False) -> int:
    load_env()
    checks = []

    def add(status, message):
        checks.append((status, message))

    add("OK" if sys.version_info >= (3, 9) else "FAIL", f"python {sys.version.split()[0]} (need 3.9+)")
    home = devto_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        probe = home / ".doctor-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("OK", f"home writable: {home}")
    except OSError as error:
        add("FAIL", f"home not writable: {home} ({error})")
    try:
        with closing(connect()) as conn:
            add("OK", f"database schema {meta_get(conn, 'schema_version', '?')}: {db_path()}")
            try:
                rows = parse_log() if log_path().is_file() else []
                add("OK", f"log.md parses: {len(rows)} post row(s)")
                if log_path().is_file():
                    text = log_path().read_text(encoding="utf-8")
                    table = re.split(r"(?m)^## ", text, maxsplit=1)[0]
                    header = None
                    for line in table.splitlines():
                        if line.strip().startswith("|"):
                            cells = split_md_row(line)
                            if not is_separator_row(cells):
                                header = cells
                                break
                    if header is None:
                        add("WARN", "log.md has no posts table yet (run init)")
                    else:
                        missing = [c for c in COLUMNS if c not in header]
                        if missing:
                            add("WARN", "log.md header lacks columns: " + ", ".join(missing) +
                                " (the next write upgrades it)")
                        else:
                            add("OK", "log.md header has every tracked column")
                else:
                    add("WARN", f"log.md missing: {log_path()} (run init)")
            except SystemExit:
                add("FAIL", "log.md is not a valid post table; fix the row the error names")
            last_audit = meta_get(conn, "last_audit")
            if weights_path().is_file():
                doc = load_json(weights_path(), {}) or {}
                generated = doc.get("generated_at")
                if last_audit and generated and generated < last_audit:
                    add("WARN", "weights.json is older than the last applied audit (re-run audit --apply)")
                else:
                    add("OK", f"weights.json readable ({len(doc.get('formulas', []))} formulas)")
            else:
                add("WARN", "weights.json missing (run init)")
            stats = {
                "formulas": conn.execute("SELECT COUNT(*) FROM formula_state").fetchone()[0],
                "tags": conn.execute("SELECT COUNT(*) FROM tag_state").fetchone()[0],
                "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "history": conn.execute("SELECT COUNT(*) FROM metrics_history").fetchone()[0],
                "followers": conn.execute("SELECT COUNT(*) FROM followers").fetchone()[0],
            }
            add("OK", "state: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
    except sqlite3.Error as error:
        add("FAIL", f"database error: {error}")
    for kind in ("formulas", "tags", "rubric", "slop"):
        path = config_path(kind)
        if path.is_file():
            add("OK", f"{kind} config: {path}")
        else:
            add("WARN" if kind in ("rubric", "slop") else "FAIL",
                f"{kind} config missing: {path} (is the {CONFIG_FILES[kind][0]} skill installed?)")
    add("OK" if api_key() else "WARN",
        "DEVTO_API_KEY present" if api_key() else "DEVTO_API_KEY missing (needed for import/fetch)")
    if online:
        if api_key():
            me = api_get("/users/me", required=False)
            if isinstance(me, dict):
                add("OK", f"API reachable; followers_count={me.get('followers_count', '?')}, "
                          f"username={me.get('username', '?')}")
            else:
                add("FAIL", "API request failed; check DEVTO_API_KEY and network")
        else:
            add("WARN", "skipped online check: no API key")
    for status, message in checks:
        print(f"{status:<4} {message}")
    failed = any(status == "FAIL" for status, _ in checks)
    print("\n" + ("doctor found problems to fix." if failed else "doctor: no blocking problems."))
    return 1 if failed else 0


def migrate_cmd():
    load_env()
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        if not log_path().is_file():
            write_log(rows)
        result = compute_learning(rows, conn)
        write_weights_file(result)
        print(f"Schema {SCHEMA_VERSION} ready at {db_path()}.")
        print(f"Posts synced from log.md: {len(rows)}")
        print(f"Weights seeded from installed JSON defaults: {len(result['formulas'])} formulas, "
              f"{len(result['tags'])} tags, {len(result['rubric'])} rubric items.")
        print(f"Follower snapshots: {len(read_followers())}")
        print("Legacy per-skill JSON state is no longer written; weights now live in devto.db and weights.json.")


# --------------------------------------------------------------------------- add / log-event


def find_row(rows: list, text: str):
    target = str(text or "").strip()
    if not target:
        return None
    target_norm = normalize_title(target)
    canonical = target.rstrip("/").lower()
    for row in rows:
        if row.get("canonical", "").strip().rstrip("/").lower() == canonical and canonical not in ("", "-"):
            return row
        title_norm = normalize_title(row.get("title", ""))
        if title_norm and target_norm and (title_norm == target_norm or target_norm in title_norm or title_norm in target_norm):
            return row
    return None


def add_cmd(args):
    if not args.title.strip():
        fail("--title is required")
    formulas = formulas_config().get("formulas", [])
    formula = ""
    if args.formula:
        resolved = resolve_formula_id(args.formula, formulas)
        if not resolved:
            valid = ", ".join(f"{f['id']} {f['name']}" for f in formulas) or "(no formulas config found)"
            fail(f"Unknown formula {args.formula!r}. Valid formulas: {valid}")
        formula = resolved
    row = normalize_row({
        "date": args.date or datetime.now(timezone.utc).date().isoformat(),
        "title": args.title.strip(),
        "formula_id": formula,
        "tags": normalize_tag_string(args.tags),
        "cover": args.cover or "-",
        "canonical": args.canonical or "-",
        "series": args.series or "-",
        "published": args.published or "draft",
        "human_score": str(args.human_score) if args.human_score is not None else "",
        "first line": getattr(args, "first_line", "") or "",
    })
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        existing = find_row(rows, row["title"]) if row["title"] else None
        if existing:
            for key in ("date", "title", "formula_id", "tags", "cover", "canonical", "series",
                        "published", "human_score", "first line"):
                if key == "formula_id" and not row["formula_id"]:
                    continue
                if row.get(key):
                    existing[key] = row[key]
            save_posts(conn, rows)
            print(f"Updated log row: {existing['date']}  {existing['title']}  [{existing['formula_id'] or 'formula?'}]")
        else:
            save_posts(conn, rows + [row])
            print(f"Added log row: {row['date']}  {row['title']}  [{row['formula_id'] or 'formula?'}]")
        print(f"Log: {log_path()}")


def log_event_cmd(args):
    kind = args.kind.strip().lower()
    if kind not in ("comment", "reply", "profile", "slop", "custom"):
        fail("--kind must be one of: comment, reply, profile, slop, custom")
    target = (args.target or "").strip()
    if kind == "profile":
        valid = [item["id"] for item in rubric_config().get("items", [])]
        if target and target not in valid:
            fail(f"Unknown profile rubric item {target!r}. Valid: {', '.join(valid) or '(no rubric config found)'}")
    if kind == "profile" and (args.note or "").strip().lower() not in ("fix", "fixed", "skip", "skipped"):
        fail("For --kind profile, --note must be fix or skip")
    post_ref = None
    with closing(connect()) as conn:
        rows = sync_posts(conn)
        if args.post:
            matched = find_row(rows, args.post)
            post_ref = post_id(matched) if matched else args.post
        conn.execute(
            "INSERT INTO events (kind, post_key, target, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (kind, post_ref, target, (args.note or "").strip(), now_iso()),
        )
        conn.commit()
    label = f"'{kind}'"
    if kind == "profile":
        label = f"profile {target} {args.note}"
    elif args.post:
        label = f"{kind} on {args.post}"
    print(f"Logged {label}.")


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dev-learn.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command")

    init = sub.add_parser("init", help="create devto.db/log.md/weights.json and print next steps")
    init.add_argument("--demo", action="store_true", help="seed 12 sample posts and apply the learning model")
    init.add_argument("--import", dest="import_articles", action="store_true",
                      help="also import published articles from the dev.to API (needs DEVTO_API_KEY)")

    imp = sub.add_parser("import", help="add published dev.to articles missing from log.md")
    imp.add_argument("--apply", action="store_true", help="write the new rows (default: dry-run)")
    imp.add_argument("--json", action="store_true", help="machine-readable output")

    fetch_p = sub.add_parser("fetch", help="pull metrics from the dev.to API")
    fetch_p.add_argument("--apply", action="store_true", help="write log.md and devto.db (default: dry-run)")

    for name, help_text in (("audit", "recalculate weights from audited posts"),
                            ("status", "alias for audit; current weights and evidence")):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--apply", action="store_true", help="write weights.json and the evidence ledger")
        cmd.add_argument("--json", action="store_true", help="machine-readable output")

    rep = sub.add_parser("report", help="follower snapshots, mean engagement and current weights")
    rep.add_argument("--write", action="store_true", help="also write report.md in DEVTO_HOME")
    rep.add_argument("--json", action="store_true", help="machine-readable output")

    add_p = sub.add_parser("add", help="append or update one post row in log.md")
    add_p.add_argument("--date", default="", help="publish date YYYY-MM-DD (default: today UTC)")
    add_p.add_argument("--title", required=True)
    add_p.add_argument("--formula", default="", help="formula ID or name, e.g. '#9' or '#9 Comparison'")
    add_p.add_argument("--tags", default="", help="comma-separated lowercase tags")
    add_p.add_argument("--cover", default="")
    add_p.add_argument("--canonical", default="")
    add_p.add_argument("--series", default="")
    add_p.add_argument("--published", default="")
    add_p.add_argument("--human-score", dest="human_score", default=None)
    add_p.add_argument("--first-line", dest="first_line", default="")

    event = sub.add_parser("log-event", help="record a comment, reply, profile fix/skip or slop note")
    event.add_argument("--kind", required=True, help="comment, reply, profile, slop or custom")
    event.add_argument("--target", default="", help="angle, reply type, rubric item id, or note topic")
    event.add_argument("--post", default="", help="post title, URL or canonical URL")
    event.add_argument("--note", default="", help="short note (profile: fix or skip)")

    doctor = sub.add_parser("doctor", help="check key, schema, log, configs and sibling skills")
    doctor.add_argument("--online", action="store_true", help="also call GET /users/me to test the key")

    sub.add_parser("migrate", help="rebuild devto.db from log.md and legacy JSON state")
    return parser


def main():
    write_utf8_stdout()
    load_env()
    parser = build_parser()
    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(0)
    try:
        if args.command == "init":
            init_cmd(demo=args.demo, import_flag=args.import_articles)
        elif args.command == "import":
            import_articles(apply=args.apply, as_json=args.json)
        elif args.command == "fetch":
            fetch(args.apply)
        elif args.command in ("audit", "status"):
            run_audit(args.apply, args.json)
        elif args.command == "report":
            report(write=args.write, as_json=args.json)
        elif args.command == "add":
            add_cmd(args)
        elif args.command == "log-event":
            log_event_cmd(args)
        elif args.command == "doctor":
            sys.exit(doctor_cmd(online=args.online))
        elif args.command == "migrate":
            migrate_cmd()
        else:
            parser.print_help()
            sys.exit(2)
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
