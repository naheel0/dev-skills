---
name: dev-learn
license: MIT
compatibility: Requires Python 3.9+ and network access to the dev.to API for fetch.
description: >-
  Close the dev.to feedback loop after an audit - re-weight title formulas
  and tags from your own audited posts, and feed the updated weights back into
  the next dev-post draft. Run after /dev-audit once the post log has data.
---

# dev-learn

Turns what `/dev-audit` found into weights the next `/dev-post` draft actually uses.

`log.md + devto.db` -> `/dev-audit` -> `dev-learn.py audit --apply` -> `weights.json` -> next draft.

## State

Everything lives in `DEVTO_HOME` (default `~/.claude/devto`):

- `devto.db` - SQLite source of truth: posts, metrics history, followers, formula/tag/rubric state, evidence, events, meta.
- `log.md` - human-readable mirror of the posts table. You and the skills can still edit it; `dev-learn.py` syncs it into the DB before every command.
- `weights.json` - generated weights the other skills read (`dev-post`, `dev-plan`, `/dev-audit`). Never edit by hand; rerun `audit --apply`.
- `followers.csv` - generated mirror of the follower snapshots (`report`, `fetch`).
- `.env` - optional `DEVTO_API_KEY=...` (also loaded from the environment). Quoted values and an `export ` prefix are accepted.

The packaged JSON files in the skill folders (`dev-post/title-formulas.json`, `dev-post/tag-suggestions.json`, `dev-profile/rubric.json`, `dev-human/slop.json`) are immutable seed defaults. On first use the DB seeds learned weights from them, so an existing install keeps what the old JSON-mutating script learned. Existing `log.md` rows (including the old 14-column header) are padded with blank new columns and kept; legacy `followers.csv` is imported. `migrate` rebuilds/refreshes the DB from `log.md` and prints what it found.

## First-time setup

```bash
npx @naheel0/dev-skills init            # create DB/log/weights, check key
npx @naheel0/dev-skills init --demo     # try it with 13 sample posts
npx @naheel0/dev-skills doctor          # key, schema, log, configs
npx @naheel0/dev-skills doctor --online # also calls GET /users/me
```

The `dev-skills` npm wrapper forwards every command to the Python engine in
this skill folder, so you do not have to type the script path. If you skip the
wrapper, use `python3 ~/.agents/skills/dev-learn/dev-learn.py <command>` (or
`python "$HOME\.agents\skills\dev-learn\dev-learn.py" <command>` in Windows
PowerShell) instead.

## Fetch the numbers first

Copy-pasting analytics by hand is why the loop never starts. With a dev.to API
key, `fetch` fills the blank `views`, `reactions`, `comments`,
`followers_at_publish`, `engagement_rate` and `comment_ratio` cells for you
(`reach_multiple` refreshes on every run - see below):

```bash
export DEVTO_API_KEY=...   # https://dev.to/settings/extensions
# or put DEVTO_API_KEY=... in ~/.claude/devto/.env - the script loads that
# file itself, because environment variables do not survive between sessions
npx @naheel0/dev-skills fetch          # dry-run
npx @naheel0/dev-skills fetch --apply  # write log.md and devto.db
```

It reads `GET /api/articles/me/published` once for views, reactions and
comments (`page_views_count` matched the old `GET /api/analytics/totals`
exactly, so that per-article call is gone) and `GET /api/users/me` once for
`followers_count`. Raw counts and `reach_multiple` refresh every run - the API
owns them; anything you typed by hand is written only when its cell is blank.
Published articles with no log row are printed instead of skipped silently -
add them with `import --apply`.

`import` lists published articles missing from `log.md`, infers the formula
where it is obvious (and leaves it blank otherwise), lowercases tags, and
never overwrites a row you already have:

```bash
npx @naheel0/dev-skills import          # dry-run
npx @naheel0/dev-skills import --apply
```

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

Each `fetch --apply` also records today's `followers_count` (one row per UTC
day, so a second run the same day replaces that day's row instead of piling
up) in `devto.db`, mirrored to `followers.csv`. Dry-run only prints what it
would record. `report` prints that snapshot series with the running delta plus
mean engagement from the log, logged events, and the current moved weights;
`report --write` also saves `report.md`. That is the growth and monthly readout.

## Run it

`npx skills add naheel0/dev-skills` installs the skills to `~/.agents/skills`,
the portable directory agents discover skills from. Run commands through the
wrapper from any directory:

```bash
npx @naheel0/dev-skills audit          # dry-run
npx @naheel0/dev-skills audit --apply  # apply once
```

Without the wrapper, run the script from the installed `dev-learn` skill
directory:

```bash
python3 ~/.agents/skills/dev-learn/dev-learn.py audit          # dry-run
python3 ~/.agents/skills/dev-learn/dev-learn.py audit --apply   # apply once
```

Windows PowerShell:

```powershell
python "$HOME\.agents\skills\dev-learn\dev-learn.py" audit
python "$HOME\.agents\skills\dev-learn\dev-learn.py" audit --apply
```

`status` is an alias for `audit`; `audit --json` / `status --json` emit machine-readable output.

## Learning rule (evidence-gated)

- **Account gate:** at least 10 audited posts (rows with a valid `engagement_rate`). Below that, every weight stays where it is.
- **Minimum sample:** a formula or tag needs at least 3 audited posts using it. Fewer = `insufficient`, prior weight kept.
- **Baseline:** recency-weighted mean engagement of all audited posts (180-day half-life relative to the newest post).
- **Shrunk mean:** the tactic's recency-weighted mean is shrunk toward the account baseline with pseudo-count k=3, so three lucky posts cannot outrank a real pattern.
- **Verdict:** promote when shrunk mean >= 1.25x baseline (weight 1.1), demote when <= 0.5x baseline (weight 0.9), otherwise hold (weight 1.0). Nothing is deleted or archived.
- **Exact matching:** formula IDs are canonical (`#9`, `9`, `#9 Comparison`, `Comparison` all mean `#9`); tags are matched as exact lowercase tokens from the `tags` column, never by substring. Unknown formula labels are listed under `unrecognized_formulas`, not guessed into a bucket.
- **Rubric:** `dev-profile` items are seeded from `rubric.json`; fixes/skips recorded with `log-event --kind profile` are counted and reported, not auto-reweighted.
- **Slop:** `dev-human/slop.json` is untouched. Slop words are voice-specific; review them manually from `humanize.py --report`.

`audit --apply` writes `weights.json`, updates `formula_state`/`tag_state`/`rubric_state`, and refreshes the `evidence` table in `devto.db` with one row per tactic (`uses`, `wins`, `mean_rate`, `baseline`, `shrunk_rate`, `weight`, `verdict`). Re-running on the same posts is idempotent because weights are recomputed from the evidence, not accumulated.

Missing sibling skills are skipped, not fatal: if `dev-profile` is not installed, the rubric section is empty and the rest still applies.

## Recording events and rows

Other skills record distribution work in `events` instead of appending free text to `log.md`:

```bash
npx @naheel0/dev-skills add --title "..." --formula "#9" --tags "webdev, python"
npx @naheel0/dev-skills log-event --kind comment --target follow-up --post "Post title" --note "posted"
npx @naheel0/dev-skills log-event --kind reply --target correction --post "Post title"
npx @naheel0/dev-skills log-event --kind profile --target bio --note fix
npx @naheel0/dev-skills log-event --kind slop --target "delve" --note "recurring"
```

Kinds: `comment`, `reply`, `profile`, `slop`, `custom`. For `profile`, `--target` must be a rubric item id and `--note` must be `fix` or `skip`. `add` upserts by title/canonical and canonicalizes the formula ID; unknown formula names fail with the valid list.

## Rules

- Never delete a formula, tag, or item. Demote only to 0.9; hold is 1.0; promote is 1.1.
- Dry-run first and show the user the proposal before `--apply`.
- Demotion is relative to this account's own baseline, not an absolute threshold.
- After `--apply`, hand off to `/dev-post` so the next draft picks up `weights.json`.
- Column order in `log.md`: `date, title, formula_id, tags, cover, canonical, series, published, views, reactions, comments, followers_at_publish, engagement_rate, comment_ratio, reach_multiple, human_score, audit_rank, first line`. Escape literal pipes as `\|`; a row with more cells than the header fails loudly instead of dropping data; extra columns and `## ` sections after the table are preserved.

## Skipped

- No auto-posting or editing on dev.to; the script only reads the API.
- No automatic `--apply`; a person decides when weights change.
- No archive/deletion and no cumulative +0.1/-0.1 weights: the old rule drifted on noise (about 4-5 of 12 weights moved per pure-noise run).
