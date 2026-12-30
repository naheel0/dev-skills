#!/usr/bin/env python3
"""Score a dev.to draft for human-likeness using five local heuristics.

Also flags structural tells from slop.json (patterns are editable).

Usage:
    python3 detect.py draft.txt
    python3 detect.py before.txt after.txt   # prove the delta
    python3 detect.py draft.txt --json       # machine-readable
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import humanize as _humanize  # noqa: E402  (sibling module, single source for slop + protection)

SLOP = _humanize.SLOP
REPLACEMENTS = SLOP["replacements"]


# Calibration constants. Solved against 38 live dev.to articles (see
# test_dev_human.py): before tuning, 47% of real published posts failed this
# panel; after, 8%. Change one of these and re-run the tests.
BURST_SCALE = 130
SPEC_SCALE = 10
SLOP_PENALTY = 40
FINGERPRINT_PENALTY = 20
VOICE_FLOOR = 45
VOICE_SCALE = 7
VOICE_CAP = 55


def load(path: str) -> str:
    """Read a draft whatever its encoding. Windows editors default to cp1252."""
    raw = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    # Last resort: never crash on a draft the user can still read.
    return raw.decode("utf-8", errors="replace")


def prose_only(text: str) -> str:
    """Text outside code blocks, inline code, URLs, HTML tags and front matter."""
    return "".join(
        " " if protected else chunk
        for protected, chunk in _humanize.split_protected(text)
    )


def masked(text: str) -> str:
    """Protected regions replaced by spaces, newlines kept so line numbers survive."""
    pieces = []
    for protected, chunk in _humanize.split_protected(text):
        pieces.append(re.sub(r"[^\n]", " ", chunk) if protected else chunk)
    return "".join(pieces)


def sentences(text: str) -> list:
    return [s.strip() for s in re.split(r"[.!?]+", text) if s.strip()]


def burstiness(text: str) -> int:
    """Sentence-length variation. Higher = more human."""
    sents = sentences(prose_only(text))
    if not sents:
        return 0
    lengths = [len(s.split()) for s in sents]
    mean = sum(lengths) / len(lengths)
    if mean == 0:
        return 0
    variance = sum((l - mean) ** 2 for l in lengths) / len(lengths)
    # Scale 0-100 by coefficient of variation. 130 was solved so the median
    # real article lands near 85 instead of pinning at 100 on every post.
    return min(100, int((variance ** 0.5) / mean * BURST_SCALE)) if mean else 0


def specificity(text: str) -> int:
    """Numbers, names, concrete markers per 100 words."""
    prose = prose_only(text)
    words = prose.split()
    if not words:
        return 0
    numbers = len(re.findall(r"\b\d[\d,.%]*\b", prose))
    # Capitalized mid-sentence words as proxy for names/concrete markers.
    names = len(re.findall(r"(?<=\s)[A-Z][a-z]+(?=\s|[.!?,])", prose))
    score = (numbers + names) / len(words) * 100
    return min(100, int(score * SPEC_SCALE))


def slop_density(text: str) -> int:
    """Inverse: fewer slop hits = higher score. Code and URLs are not prose."""
    prose = prose_only(text)
    words = prose.split()
    if not words:
        return 100
    hits = 0
    for slop_word in REPLACEMENTS:
        hits += len(re.findall(r"(?<!\w)" + re.escape(slop_word) + r"(?!\w)", prose, re.IGNORECASE))
    density = hits / len(words) * 100
    # Inverse scale: 0 hits = 100, high density = 0.
    return max(0, 100 - int(density * SLOP_PENALTY))


def fingerprint(text: str) -> int:
    """Invisible chars, em dashes, curly quotes per 1k chars. Fewer = higher."""
    if not text:
        return 100
    bad = len(re.findall(
        r"[\u200b\u200c\u200d\u2060\ufeff\u00ad\u2014\u2013\u201c\u201d\u2018\u2019\u2026\u2022\u00a0]",
        text,
    )) + len(re.findall(r"[\U000E0000-\U000E007F]", text))
    per_1k = bad / len(text) * 1000
    return max(0, 100 - int(per_1k * FINGERPRINT_PENALTY))


def voice(text: str) -> int:
    """Contractions, first person, varied structure. Higher = more human."""
    prose = prose_only(text)
    if not prose.strip():
        return 0
    contractions = len(re.findall(r"\b(?:don't|can't|won't|it's|you're|we're|i'm|let's|isn't|aren't)\b", prose, re.IGNORECASE))
    first_person = len(re.findall(r"\b(?:I|me|my|myself|we|us|our)\b", prose, re.IGNORECASE))
    words = prose.split()
    if not words:
        return 0
    # Real dev.to articles put 2-15% of words in this class (median ~6%).
    # A pure linear scale set the floor too high and failed formal-but-human
    # writing, so treat "some voice" as sufficient and reward more up to a cap.
    density = (contractions + first_person) / len(words) * 100
    return VOICE_FLOOR + min(VOICE_CAP, int(density * VOICE_SCALE))


def structural_flags(text: str) -> list:
    """Return [{line, tell, excerpt, advice}] for tells in prose (never code/URLs)."""
    checked = masked(text)
    lines = text.splitlines()
    flags = []
    for tell in SLOP.get("structural_tells", []):
        name = tell.get("name", "")
        if tell.get("check") == "uniform":
            flags.extend(_uniform_flags(checked, lines, tell))
            continue
        pattern = tell.get("pattern")
        if not pattern:
            continue
        try:
            regex = re.compile(pattern)
        except re.error:
            continue
        for match in regex.finditer(checked):
            line_no = checked.count("\n", 0, match.start()) + 1
            excerpt = lines[line_no - 1].strip()[:110] if line_no <= len(lines) else ""
            flags.append({
                "line": line_no, "tell": name, "excerpt": excerpt,
                "advice": tell.get("advice", ""),
            })
    flags.sort(key=lambda f: (f["line"], f["tell"]))
    return flags


def _uniform_flags(checked: str, lines: list, tell: dict) -> list:
    """Flag flat sentence lengths or mechanically even bullet lists."""
    flags = []
    sents = sentences(checked)
    lengths = [len(s.split()) for s in sents if s.split()]
    if len(lengths) >= 4:
        mean = sum(lengths) / len(lengths)
        if mean > 0:
            var = sum((n - mean) ** 2 for n in lengths) / len(lengths)
            if (var ** 0.5) / mean < 0.18:
                flags.append({
                    "line": 1, "tell": tell.get("name", ""),
                    "excerpt": f"sentence lengths: {min(lengths)}-{max(lengths)} words (mean {mean:.1f})",
                    "advice": tell.get("advice", ""),
                })
    bullets = [ln for ln in checked.splitlines() if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", ln)]
    if len(bullets) >= 4:
        counts = [len(re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", b).split()) for b in bullets]
        mean = sum(counts) / len(counts)
        if mean > 0 and (sum((n - mean) ** 2 for n in counts) / len(counts)) ** 0.5 < 1.5:
            flags.append({
                "line": 1, "tell": tell.get("name", ""),
                "excerpt": f"{len(bullets)} bullets, {min(counts)}-{max(counts)} words each",
                "advice": tell.get("advice", ""),
            })
    return flags


def score(text: str) -> dict:
    return {
        "BURSTINESS": burstiness(text),
        "SPECIFICITY": specificity(text),
        "SLOP DENSITY": slop_density(text),
        "FINGERPRINT": fingerprint(text),
        "VOICE": voice(text),
    }


def verdict(scores: dict) -> str:
    mean = sum(scores.values()) / len(scores)
    weakest = min(scores.values())
    if mean >= 70 and weakest >= 55:
        return "PASS"
    if mean >= 55 and weakest >= 40:
        return "REVIEW"
    return "FAIL"


def _write_utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def evaluate(path: str, words_limit: int = 80) -> dict:
    text = load(path)
    scores = score(text)
    words = len(text.split())
    return {
        "path": path,
        "scores": scores,
        "verdict": verdict(scores),
        "words": words,
        "advisory": words < words_limit,
        "structural": structural_flags(text),
    }


def main():
    _write_utf8_stdout()
    args = sys.argv[1:]
    as_json = "--json" in args
    paths = [a for a in args if not a.startswith("--")]
    if not paths or "-h" in args or "--help" in args:
        print(__doc__)
        sys.exit(0 if ("-h" in args or "--help" in args) else 1)

    before = evaluate(paths[0])
    after = evaluate(paths[1]) if len(paths) > 1 else None

    if as_json:
        print(json.dumps({"before": before, "after": after}, indent=2, ensure_ascii=False))
        return

    if before["advisory"]:
        # Burstiness needs several sentences to mean anything; at this length a
        # FAIL would be about the sample size, not the writing.
        print(f"note: {before['words']} words - under ~80 the checks are noisy, "
              f"treat the verdict as advisory")

    def show(label, result):
        print(f"{label}: {result['path']}")
        for k, v in result["scores"].items():
            print(f"  {k}: {v}")
        print(f"  verdict: {result['verdict']}")
        if result["structural"]:
            print(f"  structural tells (rewrite by hand): {len(result['structural'])}")
            for flag in result["structural"][:12]:
                print(f"    L{flag['line']}  {flag['tell']}: \"{flag['excerpt']}\"")
                if flag["advice"]:
                    print(f"          -> {flag['advice']}")

    show("BEFORE", before)
    if after:
        print()
        show("AFTER", after)
        print(f"\nDelta: mean {sum(before['scores'].values())/5:.0f} -> "
              f"{sum(after['scores'].values())/5:.0f}")


if __name__ == "__main__":
    main()
