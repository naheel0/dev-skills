#!/usr/bin/env python3
"""Score a dev.to draft for human-likeness using five local heuristics.

Usage:
    python3 detect.py draft.txt
    python3 detect.py before.txt after.txt   # prove the delta
"""
import json
import re
import sys
from pathlib import Path

SLOT = Path(__file__).with_name("slop.json")
with SLOT.open("r", encoding="utf-8") as f:
    SLOP = json.load(f)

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


def sentences(text: str) -> list:
    return [s.strip() for s in re.split(r"[.!?]+", text) if s.strip()]


def burstiness(text: str) -> int:
    """Sentence-length variation. Higher = more human."""
    sents = sentences(text)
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
    words = text.split()
    if not words:
        return 0
    numbers = len(re.findall(r"\b\d[\d,.%]*\b", text))
    # Capitalized mid-sentence words as proxy for names/concrete markers.
    names = len(re.findall(r"(?<=\s)[A-Z][a-z]+(?=\s|[.!?,])", text))
    score = (numbers + names) / len(words) * 100
    return min(100, int(score * SPEC_SCALE))


def slop_density(text: str) -> int:
    """Inverse: fewer slop hits = higher score."""
    words = text.split()
    if not words:
        return 100
    hits = 0
    for slop_word in REPLACEMENTS:
        hits += len(re.findall(r"\b" + re.escape(slop_word) + r"\b", text, re.IGNORECASE))
    density = hits / len(words) * 100
    # Inverse scale: 0 hits = 100, high density = 0.
    return max(0, 100 - int(density * SLOP_PENALTY))


def fingerprint(text: str) -> int:
    """Invisible chars, em dashes, curly quotes per 1k chars. Fewer = higher."""
    if not text:
        return 100
    bad = len(re.findall(r"[\u200b\u200c\u200d\u2060\ufeff\u2014\u2013\u201c\u201d\u2018\u2019\u2026\u2022\u00a0]", text))
    per_1k = bad / len(text) * 1000
    return max(0, 100 - int(per_1k * FINGERPRINT_PENALTY))


def voice(text: str) -> int:
    """Contractions, first person, varied structure. Higher = more human."""
    if not text:
        return 0
    contractions = len(re.findall(r"\b(?:don't|can't|won't|it's|you're|we're|i'm|let's|isn't|aren't)\b", text, re.IGNORECASE))
    first_person = len(re.findall(r"\b(?:I|me|my|myself|we|us|our)\b", text, re.IGNORECASE))
    words = text.split()
    if not words:
        return 0
    # Real dev.to articles put 2-15% of words in this class (median ~6%).
    # A pure linear scale set the floor too high and failed formal-but-human
    # writing, so treat "some voice" as sufficient and reward more up to a cap.
    density = (contractions + first_person) / len(words) * 100
    return VOICE_FLOOR + min(VOICE_CAP, int(density * VOICE_SCALE))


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


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    before_path = sys.argv[1]
    after_path = sys.argv[2] if len(sys.argv) > 2 else None

    before = load(before_path)
    s_before = score(before)
    v_before = verdict(s_before)

    words = len(before.split())
    if words < 80:
        # Burstiness needs several sentences to mean anything; at this length a
        # FAIL would be about the sample size, not the writing.
        print(f"note: {words} words - under ~80 the checks are noisy, "
              f"treat the verdict as advisory")

    print(f"BEFORE: {before_path}")
    for k, v in s_before.items():
        print(f"  {k}: {v}")
    print(f"  verdict: {v_before}")

    if after_path:
        after = load(after_path)
        s_after = score(after)
        v_after = verdict(s_after)
        print(f"\nAFTER: {after_path}")
        for k, v in s_after.items():
            print(f"  {k}: {v}")
        print(f"  verdict: {v_after}")
        print(f"\nDelta: mean {sum(s_before.values())/5:.0f} -> {sum(s_after.values())/5:.0f}")


if __name__ == "__main__":
    main()
