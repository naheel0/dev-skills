# dev-skills

Agent skills for developers who publish on DEV.to: draft in your voice, strip machine tells, audit what earned attention, and change a tactic only after ten audited posts. Nine skills for OpenCode, Claude Code, and any agent that loads `SKILL.md` files.

[![tests](https://github.com/naheel0/dev-skills/actions/workflows/test.yml/badge.svg)](https://github.com/naheel0/dev-skills/actions/workflows/test.yml)

![Why my AI writer waits 10 posts before learning - the dev-skills learning loop](https://img.naheel.me/img/dev-skills-cover.jpeg)

## Install

Node is only needed for `npx`; the scripts themselves need Python 3.9+.

```bash
npx skills add naheel0/dev-skills
```

The CLI prompts for your agent and scope. To take only some skills, pass `--skill`:

```bash
npx skills add naheel0/dev-skills --skill dev-post --skill dev-learn
```

The `dev-learn` helper script ships inside that skill, so it works from the folder the CLI installs. You can call it through the optional Node wrapper (`npx naheel0/dev-skills`, fetched from GitHub) instead of typing the Python path:

```bash
npx naheel0/dev-skills init     # create ~/.claude/devto: devto.db, log.md, weights.json
npx naheel0/dev-skills doctor   # check Python, API key, schema and sibling skills
```

`npx naheel0/dev-skills <command>` forwards any `dev-learn.py` command (`init`, `doctor`, `import`, `fetch`, `audit`, `report`, `add`, `log-event`, `migrate`). Manual install for OpenCode, Claude Code, and Windows PowerShell is [below](#manual-install).

## What's inside

Per-skill docs - every file each skill reads and writes, its rules and its config - live at [dev-skills.naheel.me/skills](https://dev-skills.naheel.me/skills/). This README is the index.

| skill | what it does |
|---|---|
| [`/dev-post`](skills/dev-post/SKILL.md) | Turn one raw idea into a full draft, three title options, and a copy-ready block. Never publishes without your "yes". |
| [`/dev-human`](skills/dev-human/SKILL.md) | Strip AI tells from a draft and score it against a human-sounding check. |
| [`/dev-comment`](skills/dev-comment/SKILL.md) | Write a comment on someone else's post - three angles, one full comment. |
| [`/dev-reply`](skills/dev-reply/SKILL.md) | Triage the comments under your own post and draft the replies worth sending. |
| [`/dev-plan`](skills/dev-plan/SKILL.md) | Build the week: which posts to write, formula and tags for each, when to publish, when to reply. |
| [`/dev-audit`](skills/dev-audit/SKILL.md) | Post-mortem on your published posts using analytics + `log.md`. Rank by engagement rate, not views. |
| [`/dev-learn`](skills/dev-learn/SKILL.md) | Apply the audit's findings: promote winning formulas/tags, demote losers. |
| [`/dev-profile`](skills/dev-profile/SKILL.md) | Score your dev.to profile out of 100 and rewrite the parts that lose points. |
| [`/dev-repurpose`](skills/dev-repurpose/SKILL.md) | Turn a long asset (video, newsletter, transcript) into a dev.to article with a canonical URL. |

## Why this exists

Generic writing advice is a prior. Your own posts are the evidence. These skills close the loop:

```
log.md --> dev-learn.py fetch --> /dev-audit --> dev-learn.py audit --apply --> /dev-post
           fills views,          ranks by      promotes winning                next draft
           reactions, comments,  engagement    formulas and tags,              uses the
           followers             rate,          demotes losers                 new weights
                                 not views
```

Two deliberate limits: `fetch` needs a dev.to API key, and `audit --apply` writes new weights, so it only runs when you ask. Nothing here posts to dev.to on its own.

Every platform claim in these skills - reading speed, tag limits, the reaction weighting, reaction decay, comment threading, the analytics endpoints - was taken from the Forem source or a live `api/articles` response, not from blog posts about dev.to.

## First-time setup

Every skill uses `~/.claude/devto/` for the voice profile and state. Set `DEVTO_HOME` to use another directory. Create it with `npx naheel0/dev-skills init` (or `python3 ~/.agents/skills/dev-learn/dev-learn.py init`), or make the folder yourself:

```bash
mkdir -p ~/.claude/devto
```

Windows PowerShell:

```powershell
New-Item -ItemType Directory -Force "$HOME\.claude\devto" | Out-Null
```

**`voice.md`** - your voice profile. `/dev-post` will ask for three of your own past posts and write this file if it does not exist. Do not skip it; a draft in the wrong voice is worse than no draft.

**`log.md`** - your post history, a human-readable mirror of the `devto.db` database that `dev-learn.py` keeps in sync. Start it with this header and append one row per post (or let `dev-learn.py add` write the row):

```markdown
# dev.to post log

| date | title | formula_id | tags | cover | canonical | series | published | views | reactions | comments | followers_at_publish | engagement_rate | comment_ratio | reach_multiple | human_score | audit_rank | first line |
|------|-------|------------|------|-------|-----------|--------|-----------|-------|-----------|----------|----------------------|-----------------|---------------|----------------|-------------|------------|------------|
```

`/dev-post` records the date, title, formula, tags, and metadata. `/dev-audit` fills in the engagement metrics later, and `fetch` fills the API numbers. `dev-learn.py` counts only posts with a valid engagement rate toward the 10-post minimum. Weights are recomputed from the evidence, so rerunning the same log does not move them again; a formula or tag needs at least 3 audited posts before its own weight can move.

## The learning loop

After a post has collected data:

```bash
export DEVTO_API_KEY=...   # https://dev.to/settings/extensions

npx naheel0/dev-skills init             # create devto.db, log.md, weights.json
npx naheel0/dev-skills import --apply   # add published posts missing from the log
npx naheel0/dev-skills fetch --apply    # fill metrics from the API
/dev-audit                      # rank by engagement rate, not views
npx naheel0/dev-skills audit            # dry-run: what would change
npx naheel0/dev-skills audit --apply    # only when you want it
npx naheel0/dev-skills report           # follower snapshots + mean engagement
/dev-post                       # next draft uses the new weights
```

The same commands work as `python3 ~/.agents/skills/dev-learn/dev-learn.py <command>` if you skip the wrapper; Claude Code and Windows PowerShell paths are in [`dev-learn/SKILL.md`](skills/dev-learn/SKILL.md). State lives in `devto.db` (SQLite) under `DEVTO_HOME`; the packaged JSON files in the skill folders are seed defaults and are never rewritten. `dev-learn.py` never deletes or archives a formula or tag: a tactic needs at least 3 audited posts, its recency-weighted mean is shrunk toward the account baseline, and it moves only to weight 1.1 (strong), 0.9 (weak) or 1.0 (hold). Slop words in `dev-human/slop.json` stay untouched for manual review. `doctor` checks the key, schema, log and missing sibling skills.

`fetch` reads `GET /api/articles/me/published` (views come from its `page_views_count`, which matched the old per-article `analytics/totals` call exactly, so that endpoint is gone) and `GET /api/users/me`. It writes only into blank cells, except the raw counts and `reach_multiple`, which refresh on every run - a number you typed by hand is never overwritten, while the API's numbers stay current. Reach divides by `followers_at_publish`, the follower count snapshotted the first time a row is fetched, instead of today's growing count. A post under 50 views keeps its engagement cell blank: at 3 views a single reaction reads as 33%, which would outrank a post with 24 views. It gets refetched once it has traffic. dev.to allows 40 keyed GETs per minute; the script paces itself at 1.6s and backs off on HTTP 429. Each `fetch --apply` also records today's follower count (one row per UTC day, stored in `devto.db` and mirrored to `~/.claude/devto/followers.csv`), and `npx naheel0/dev-skills report` prints that series with the running delta plus mean engagement - the growth/monthly readout.

## Manual install

Clone and copy into the portable skills directory that agents discover:

```bash
git clone https://github.com/naheel0/dev-skills.git
mkdir -p ~/.agents/skills
cp -r dev-skills/skills/dev-* ~/.agents/skills/
```

Windows PowerShell, run from the directory where you want to clone the repo:

```powershell
git clone https://github.com/naheel0/dev-skills.git
New-Item -ItemType Directory -Force "$HOME\.agents\skills" | Out-Null
Copy-Item -Recurse .\dev-skills\skills\dev-* "$HOME\.agents\skills\"
```

If your agent keeps skills in its own directory (such as `~/.claude/skills` or
`~/.config/opencode/skills`), copy there instead - one location only; two
copies of a skill ID means the lower-precedence copy silently goes stale.

## Requirements

Python 3.9+ for `/dev-learn`, `/dev-human` and the `/dev-audit` handoff. `/dev-post`, `/dev-reply`, `/dev-plan`, `/dev-comment`, `/dev-profile` and `/dev-repurpose` are instructions only.

## Tests

```bash
python -m unittest -v test_dev_learn test_dev_human test_contract
npm test                         # CLI wrapper (Node 18+)
```

Tests run on Linux, Windows and macOS with Python 3.9 and 3.14 in CI. They cover the evidence-gated learning rule and its idempotency, migration from the old log and JSON state, the API client (the 429 retry, bodyless errors, and the fetch orchestration: one call per endpoint, filled rows left alone), the view floor that keeps a 3-view post from outranking a real one, log/table safety, the event ledger, the humanizer's protection of code/URLs/front matter and its calibration against live dev.to articles, and doc/state contracts such as canonical formula IDs and the log header.

## License

MIT. See [LICENSE](LICENSE).
