---
name: dev-learn
license: MIT
compatibility: Requires Python 3.9+ and network access to the dev.to API for fetch.
description: >-
  Close the dev.to feedback loop after an audit - promote winning title
  formulas and tags, demote losers, and feed the updated weights back into
  the next dev-post draft. Run after /dev-audit once the post log has data.
---

# dev-learn

Turns what `/dev-audit` found into weights the next `/dev-post` draft actually uses.

`analytics + ~/.claude/devto/log.md` -> `/dev-audit` -> `dev-learn.py audit --apply` -> reweighted formulas/tags -> next draft.

## When to run

After `engagement_rate` is filled for at least 10 posts - by `/dev-audit` or by
`dev-learn.py fetch` below. Rows without a valid engagement rate do not count.
Each post is applied once; rerunning the same log will not increase weights again.

## Fetch the numbers first

Copy-pasting analytics by hand is why the loop never starts. With a dev.to API
key, `fetch` fills the blank `views`, `reactions`, `comments`,
`followers_at_publish`, `engagement_rate` and `comment_ratio` cells for you
(`reach_multiple` refreshes on every run - see below):

```bash
export DEVTO_API_KEY=...   # https://dev.to/settings/extensions
# or put DEVTO_API_KEY=... in ~/.claude/devto/.env - the script loads that
# file itself, because environment variables do not survive between sessions
python3 ~/.agents/skills/dev-learn/dev-learn.py fetch          # dry-run
python3 ~/.agents/skills/dev-learn/dev-learn.py fetch --apply  # write log.md
```

It reads `GET /api/articles/me/published` once for views, reactions and
comments (`page_views_count` matched the old `GET /api/analytics/totals`
exactly, so that per-article call is gone) and `GET /api/users/me` once for
`followers_count`. Raw counts and `reach_multiple` refresh every run - the API
owns them; anything you typed by hand is written only when its cell is blank.
Published articles with no log row are printed instead of skipped silently.
Engagement and comment rates are withheld until a post passes `MIN_VIEWS` (50)
views - below that only raw counts and `reach_multiple` fill, and the 10-post
learning gate stays closed by design.

`reach_multiple` is views / `followers_at_publish`: the follower count
snapshotted the first time a row is fetched, so reach stops improving
retroactively as your follower count grows. Rows written before that column
existed recover the snapshot from their stored reach (views / reach).
`GET /api/users/me` returns `good_standing_followers_count`, which excludes
suspended accounts and is cached server-side for 24h. Treat it as a rough
multiple, and read the caveat in `dev-audit` about follower farming before
drawing conclusions from it.

Each `fetch --apply` also appends today's `followers_count` to
`~/.claude/devto/followers.csv` - one row per UTC day, so a second run the same
day replaces that day's row instead of piling up. Dry-run only prints what it
would record. `python3 dev-learn.py report` prints that snapshot series with the
running delta plus the mean engagement rate from the log; that is the growth
and monthly readout, no separate skill needed.

## Run it

Run the script from the installed `dev-learn` skill directory. `npx skills add
naheel0/dev-skills` installs to `~/.agents/skills`, the portable directory
agents discover skills from:

```bash
python3 ~/.agents/skills/dev-learn/dev-learn.py audit          # dry-run
python3 ~/.agents/skills/dev-learn/dev-learn.py audit --apply   # apply once
```

Windows PowerShell:

```powershell
python "$HOME\.agents\skills\dev-learn\dev-learn.py" audit
python "$HOME\.agents\skills\dev-learn\dev-learn.py" audit --apply
```

For a project-level clone the same paths run from the project's
`.agents/skills/`. If your agent keeps skills in its own directory (such as
`~/.claude/skills`), adjust the path to match.

`status` is an alias for `audit` if you only want the current weights.

## What changes

- `dev-post/title-formulas.json` - +0.1 weight when a formula's mean engagement >= account mean, -0.1 when <= half the mean. Weight 0 moves to `archive`.
- `dev-post/tag-suggestions.json` - same rule for `broad` and `niche` tags, matched against the log's `tags` field.
- `dev-human/slop.json` - untouched. Slop words are voice-specific; review them manually from `humanize.py --report`.
- `dev-profile/rubric.json` - flagged only. Follower growth is now recorded in `followers.csv` and readable with `report`, but rebalancing the rubric from it stays a manual review.

## Rules

- Never delete a formula, tag, or item. Demote to weight 0 and move to `archive`.
- Dry-run first and show the user the proposal before `--apply`.
- Demotion is relative to this account's own mean, not an absolute threshold.
- After `--apply`, hand off to `/dev-post` so the next draft picks up the new weights.

## Skipped

- No auto-fetch of dev.to analytics (needs an API key and setup); `/dev-audit` supplies the numbers.
- No new learning file format - reuses the JSON files `/dev-post` already reads.
