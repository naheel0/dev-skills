---
name: dev-post
license: MIT
description: >-
  Turn one raw idea into a dev.to article that sounds like you. Produces three
  title options, one full draft, and a copy-ready block. Never publishes
  without an explicit yes. Optional: can publish via Forem API if DEVTO_API_KEY
  is present.
---

# dev-post

Turns one raw idea into a dev.to article that sounds like the person who wrote
it. Optimized for dev.to's audience (beginner–intermediate web/dev tech),
feed ranking (reactions, then comments), and syndication best practices
(canonical URL, cover image, tags, meta description).

## Before you write

1. Read `~/.claude/devto/voice.md` if it exists. That file is the user's
   voice profile: how they talk, what they never say, who they are talking to.
   If it does not exist, ask for **three of their own past posts** (dev.to or
   elsewhere), infer the voice from those, and write the file. Do not skip
   this and do not invent a voice. An article in the wrong voice is worse
   than no article.
2. Read `title-formulas.json` and `tag-suggestions.json` in this folder. If
   `~/.claude/devto/weights.json` (or `DEVTO_HOME/weights.json`) exists, its
   `formulas[].weight` and `tags.broad`/`tags.niche` weights override the
   packaged defaults - those are the learned weights from `dev-learn.py`.
3. If the idea is thin - "post about AI" - do not pad it. Ask one batched
   question: what happened, to whom, and what did it cost or return. An
   article needs one specific true thing. Get it before writing.
4. Check `~/.claude/devto/log.md` if it exists - avoid repeating the same
   tag stack or title formula two posts in a row unless the user asks.
   Tag and formula suggestions are weighted by `dev-learn.py` audit results
   (1.1 promoted, 1.0 hold, 0.9 demoted; higher weight is more likely to be
   suggested).

## The shape

dev.to's score adds reactions at 300x and comments at 3x. Reactions are the
dominant term; comments matter but cannot carry a post alone. So:

```
Line 1     the title. Alone. <10 words and <=60 chars (65 hard max),
           keyword + optional number.
Lines 2-3  the hook. First sentence must pull the reader through.
Body       short paragraphs, 1-5 lines each, blank line between every one.
           No wall. Use H2/H3 headings only. Bold key bits.
Code       fenced markdown blocks for snippets; every block needs context.
Cover      1000×420 absolute URL. Nearly every post that lands has one;
           design at that exact ratio or dev.to crops part of it away.
CTA        one closing sentence: one specific question or one instruction.
           Never both.
Tags       up to 4, comma-separated, mixed broad + niche.
```

Length: 800–2,500 words is the working range. Under 400 reads as a note,
not an article. Over 3,000 needs to earn every line.

- **Read time**: dev.to computes `reading_time_minutes` at **275 wpm**
  (`MarkdownProcessor::ReadingTime::WORDS_READ_PER_MINUTE`).
  Sweet spot for reach: 1–3 min reads. Sweet spot for depth: 4–7 min reads.
- **Half-life**: most views land in the first week; median post half-life is
  ~4 days. Optimize for the first 7 days, not forever. Reaction points halve
  after 4 days and drop to an eighth after 7 in the hotness score, so the
  first 96 hours carry the most weight.

## The loop

**1. Pick three titles, not one.** Run the idea through `title-formulas.json`
and choose three formulas that genuinely fit it. Different formulas, not three
variations of one. Show them as three numbered lines and say which you would
ship and why, in one sentence.

**2. Draft the full article** on the strongest title.

**3. Humanize it.** Run the draft through `/dev-human` before showing it.
Every article from this skill ships humanized.

**4. Pick tags.** Up to 4 tags from `tag-suggestions.json` (weights overridden by `weights.json`) — 4 is the max,
not a quota; 3 is valid. Mix 2–3 broad
(#javascript, #webdev, #beginners, #tutorial, #programming) + 1–2 niche
(#react, #deno, #a11y, #graphql, #mcp). Flag `{{cover image URL}}` if missing.

**5. Print the block.** Copy-ready, in a fenced block, exactly as it should be
pasted into the dev.to editor (Basic Markdown supports YAML front matter;
Rich+Markdown editor uses the gear icon). Then, underneath:

```
POST READY
title:     #2 How To · Build X in N Steps
length:    1,240 words · ~5 min read
humanizer: 6 artefacts stripped, human score 86 PASS
description: 120–155 chars, complete sentence — becomes the meta description
tags:      javascript, webdev, tutorial, react
cover:     {{cover image URL}}
canonical: {{canonical URL or none}}
series:    {{series name or none}}
published: {{draft or published}}
post at:   Tuesday 9:00am ET (from your plan)

Reply "yes" to log it, or tell me what to change.
```

**5b. If `cover:` is still a placeholder, offer one.** Pick a single visual
from this post's own evidence - the number you measured, the command that
broke, the before/after - not a mood. Then give:

- prompt: <one scene, 1000×420, nothing important outside the middle>
- alt: <what the image actually shows>

Run the prompt if your agent has an image tool; otherwise paste it into
whatever you use, or upload a screenshot of the real thing. Upload it in the
dev.to editor and copy the URL back into `cover:`. Stop there.

**6. Never publish automatically.** This skill produces text. The user posts
it manually into dev.to. If `DEVTO_API_KEY` is set in the environment, you may
*offer* to publish that draft via `POST https://dev.to/api/articles` with
headers `api-key: $DEVTO_API_KEY` and
`accept: application/vnd.forem.api-v1+json`. Publishing happens only after the
user says yes to that specific post. Never read the key from a file, never echo
it, and never treat a logging yes as a publishing yes.
Field names that fail silently if wrong: the cover
is `main_image` (a wrong name returns 200 and drops the cover with no error),
tags must be sent as an array on `PUT`, and `DELETE /api/articles` has no
route. Comments are read-only - `POST /api/comments` returns 404, so
`/dev-comment` drafts get posted by hand.
On "yes", record the post with the `dev-learn` helper (from
`skills/dev-learn/`): `dev-learn.py add --title "<title>" --formula "#9"
--tags "webdev, python" --cover "<url>" --canonical "<url or ->" --series
"<name or ->" --published draft --human-score <score> --first-line "<line>"`.
That writes one row into `devto.db` and `log.md` with the date, title,
formula_id, tags, cover, canonical, series, published, human_score and first
line. If the helper is not installed, append the row to
`~/.claude/devto/log.md` using the 18-column header in the README and leave
`views`, `reactions`, `comments`, `followers_at_publish`, `engagement_rate`,
`comment_ratio`, `reach_multiple`, and `audit_rank` blank —
`dev-learn.py fetch` fills the numbers and `/dev-audit` fills the rest after
the post has collected data. Once ten posts are audited, tell the user they
can run the `dev-learn` skill to re-weight formulas and tags. Do not run it
for them - they decide when and how.

## Rules that make the difference

- **One idea per article.** If the draft has two, you have two articles. Say so.
- **Numbers over adjectives.** "$4,200" beats "a lot". If the user has not
  given you a number, ask for one rather than writing around the hole.
- **No engagement bait.** "Thoughts?" and "Agree?" are dead. The closing
  question has to be one only this article could ask.
- **Four tags maximum**, comma-separated, lowercase slugs (no spaces).
  Tags with spaces → 422 Unprocessable Entity.
- **Use a flare tag when it fits.** dev.to's 13 flare tags get their own feed
  lanes: `#ama`, `#anonymous`, `#challenge`, `#discuss`, `#explainlikeimfive`,
  `#healthydebate`, `#help`, `#jokes`, `#news`, `#showdev`, `#techtalks`,
  `#todayilearned`, `#watercooler`. `#help` prioritizes posts under 12h old
  with 5 or fewer comments. At most one — it is a distribution slot, not an
  extra keyword.
- **The title has to fit a search result.** Search engines cut titles around
  60 characters (Bing flags anything over ~65). Count characters, not words: a
  10-word title is often 70+. Tighten the formula's example rather than
  appending the tool name - `One Square Root Cost Me 4 Round-Trips and 2,488
  Tokens` (54), not `...: Tracing It With Sentry` (78). Pages built from your
  posts, including mirrors with their own domain, copy the dev.to title as
  their `<title>`, so the limit applies to the article title itself.
- **Set the meta description yourself.** When `description:` is blank, dev.to
  truncates your body to 104 characters, mid-sentence, and that is what search
  results show. Write 120–155 characters as one complete sentence: 97–99
  characters is flagged too short, and a trailing `...` means it was cut. The
  same text becomes the meta description on any site that mirrors the post.
- **Cover image must be an absolute URL.** Local paths break.
- **dev.to re-crops every cover to 1000×420 WebP with `fit=cover`.** Only a
  2.38:1 upload survives intact. A 16:9 image loses about 25% of its height,
  a 3:2 photo about 37%, a square about 58%, and a wide banner loses its
  sides instead - one 2400×300 banner measured at 70% of its width gone.
  Design at 1000×420 and put nothing that matters outside the middle.
- **Canonical URL goes on the dev.to copy, not the source.** If cross-posting
  from a personal blog, set `canonical_url` on the dev.to article pointing back
  to the original. Let the original index first.
- **AI disclosure is a native field, not a hashtag.** dev.to stores
  `ai_disclosure_level` on the article. Valid values: `no_ai`, `some_ai`,
  `fully_autonomous`, `not_disclosed`. If AI drafted or wrote it, the honest
  value is `some_ai` or `fully_autonomous` — not `no_ai`. Do not publish
  AI-generated educational content the human didn't already understand.
- **No promotional backlinks.** dev.to bans posts whose main purpose is SEO
  backlinks (except personal blog or company blog posted under that company's
  org). Disclose affiliate links clearly.
- **Pick tags by their rules, not their size.** A tag moderator can remove a
  tag, and the author cannot re-add it. The flare tags have their own rules:
  `#showdev` is for your project or launch, `#news` for a released or updated
  product with a brief summary, `#contributorswanted` for contributor
  requests, `#opensource` for running projects and licensing (no project
  promotion or contributor requests), `#beginners` for beginners (not "new to
  our tool"), `#discuss` for a question that starts a discussion.
- **If a post is flagged, loses a tag, or gets buried, appeal once.** Stop
  re-posting - a repeat makes it worse. Check for a moderator comment or a
  removed tag, fix the post against that rule, then appeal at `dev.to/appeal`.
- **Syndicating by RSS import:** imports land as drafts, the first four
  `<category>` elements become tags, and `canonical_url` is only filled when
  "Mark the RSS source as canonical URL" is ticked. Delete any `date:` line
  from an imported draft before publishing an older post.
- **Posting limits:** accounts in their first 3 days can publish 1 article
  and 1 comment per 5 minutes. Regular limits are 9 articles, 9 comments and
  10 reactions per 30 seconds.
- **Never fabricate.** No invented metrics, clients, revenue figures or
  outcomes under the user's name. If a number is needed and unknown, leave
  `{{your number}}` in the draft and flag it.
- **Accessibility:** alt text on images, H2/H3 headings, limit emoji at line
  ends, avoid fancy fonts.

## Example

```
/dev-post we built an internal tool that cut proposal time from 5 hours to 20 min
```

```
TITLES
1. #9  Comparison          I cut proposal time from 5 hours to 20 minutes with one script
2. #3  Mistake             For two years I charged clients for hours I wasted formatting
3. #1  Numbered Listicle   5 ways to automate proposals without hiring a VA

Shipping #9: the ratio is believable and the number is yours.

# I cut proposal time from 5 hours to 20 minutes with one script

The first proposal I sent took all afternoon. Not because the work was hard —
because I was formatting by hand.

[... body ...]

What's one repetitive task in your workflow you'd automate first?

---
description: How one script cut proposal writing from 5 hours to 20 minutes, why version one failed on client two, and the fix that made it reliable.
tags: javascript, automation, productivity, webdev
cover_image: https://example.com/cover.png
canonical_url: https://yourblog.com/proposal-automation
ai_disclosure_level: some_ai
```

POST READY
title:     #9 Comparison · I cut proposal time from 5 hours to 20 minutes with one script
length:    1,240 words · ~5 min read
humanizer: 6 artefacts stripped, human score 86 PASS
tags:      javascript, automation, productivity, webdev
cover:     https://example.com/cover.png
canonical: https://yourblog.com/proposal-automation
series:    none
published: draft
post at:   Tuesday 9:00am ET

Reply "yes" to log it, or tell me what to change.
```
