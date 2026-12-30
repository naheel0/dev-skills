#!/usr/bin/env python3
"""Humanize a dev.to draft: strip slop, invisible chars, bad typography.

Prose is cleaned. Fenced code blocks, inline code, URLs, HTML tags and YAML
front matter are left byte-for-byte untouched.

Usage:
    python3 humanize.py draft.txt [--report] [-o clean.txt] [--diff] [--check]
"""
import difflib
import json
import os
import re
import sys
from pathlib import Path

BASE_SLOP = Path(__file__).with_name("slop.json")


def devto_home() -> Path:
    override = os.environ.get("DEVTO_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".claude" / "devto"


def load_slop() -> dict:
    """Packaged lexicon plus an optional user overlay at ~/.claude/devto/slop.json."""
    slop = json.loads(BASE_SLOP.read_text(encoding="utf-8"))
    overlay = devto_home() / "slop.json"
    if overlay.is_file():
        try:
            extra = json.loads(overlay.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            extra = {}
        if isinstance(extra, dict):
            for key, value in extra.items():
                if key == "replacements" and isinstance(value, dict):
                    slop.setdefault("replacements", {}).update(value)
                else:
                    slop[key] = value
    return slop


SLOP = load_slop()


def reload_slop() -> dict:
    """Re-read slop.json and the overlay (used after DEVTO_HOME changes or edits)."""
    global SLOP
    SLOP = load_slop()
    return SLOP


def load(path):
    """Read a draft whatever its encoding. Windows editors default to cp1252."""
    raw = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# Each name in slop.json's invisible_chars maps to a regex character-class body.
# "delete" items are removed; "space" items become a normal space. Adding a name
# here and to slop.json is all it takes to make a new character class editable.
INVISIBLE_CLASSES = {
    "zero-width space": ("delete", "\\u200b"),
    "zero-width joiner": ("delete", "\\u200c\\u200d"),
    "word joiner": ("delete", "\\u2060\\u180e"),
    "soft hyphen": ("delete", "\\u00ad"),
    "byte-order mark": ("delete", "\\ufeff"),
    "unicode tag character": ("delete", "\\U000E0000-\\U000E007F"),
    "other format characters": ("delete", "\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2061-\\u206f\\ufff9-\\ufffb"),
    "non-breaking space": ("space", "\\u00a0\\u2007"),
    "narrow no-break space": ("space", "\\u202f\\u205f\\u3000"),
}

# Each name in slop.json's typography list maps to (pattern, replacement) rules.
TYPOGRAPHY_RULES = {
    "em dash to comma": [(re.compile(r"[ \t]*\u2014[ \t]*"), ", ")],
    "en dash to hyphen": [(re.compile(r"[ \t]*\u2013[ \t]*"), "-")],
    "curly quotes to straight": [
        (re.compile("[\u201c\u201d]"), '"'),
        (re.compile("[\u2018\u2019]"), "'"),
    ],
    "ellipsis to three dots": [(re.compile("\u2026"), "...")],
    "bullet character to hyphen": [(re.compile("\u2022"), "-")],
}

# Regions that are code, data or links and must never be rewritten.
# Order matters: fenced blocks before inline code, URLs before HTML tags.
PROTECTED_RE = re.compile(
    r"(?ms)^(?P<fence>`{3,}|~{3,})[^\n]*\n.*?^(?P=fence)[ \t]*$"
    r"|\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)"
    r"|``[^\n]+?``|`[^`\n]+`"
    r"|https?://[^\s<>\)\]\"']+"
    r"|<[^>\n]+>"
)


def _char_class(kind):
    codes = [
        codes for flag, codes in (
            INVISIBLE_CLASSES[name] for name in SLOP.get("invisible_chars", [])
            if name in INVISIBLE_CLASSES and INVISIBLE_CLASSES[name][0] == kind
        )
    ]
    if not codes:
        return None
    return re.compile("[" + "".join(codes) + "]")


def strip_invisible(text: str) -> str:
    pattern = _char_class("delete")
    return pattern.sub("", text) if pattern else text


def normalize_spaces(text: str) -> str:
    pattern = _char_class("space")
    return pattern.sub(" ", text) if pattern else text


def fix_typography(text: str) -> str:
    for name in SLOP.get("typography", []):
        for pattern, replacement in TYPOGRAPHY_RULES.get(name, []):
            text = pattern.sub(replacement, text)
    # Tidy punctuation left behind by an em dash turned into a comma.
    text = re.sub(r"  +", " ", text)
    text = re.sub(r",\s*,+", ",", text)
    text = re.sub(r",\s*([.!?;:])", r"\1", text)
    return text


def fix_slop(text: str) -> list:
    hits = []
    for slop_word, plain in SLOP.get("replacements", {}).items():
        # Whole-word/phrase only: "driver" must not be hit by "drive".
        pattern = re.compile(r"(?<!\w)" + re.escape(slop_word) + r"(?!\w)", re.IGNORECASE)

        def repl(m, plain=plain, slop_word=slop_word):
            hits.append(slop_word)
            original = m.group(0)
            if original.isupper():
                return plain.upper()
            if original[0].isupper():
                return plain.capitalize()
            return plain

        text = pattern.sub(repl, text)
    return text, hits


def split_protected(text: str):
    """Yield (is_protected, chunk) pairs covering text exactly."""
    pos = 0
    for match in PROTECTED_RE.finditer(text):
        if match.start() > pos:
            yield False, text[pos:match.start()]
        yield True, match.group(0)
        pos = match.end()
    if pos < len(text):
        yield False, text[pos:]


def clean_segment(segment: str):
    """Clean one prose segment; returns (text, slop hits)."""
    segment = strip_invisible(segment)
    segment = normalize_spaces(segment)
    segment = fix_typography(segment)
    return fix_slop(segment)


def humanize(text: str, report: bool = False):
    before = text
    pieces = []
    hits = []
    protected = 0
    for is_protected, chunk in split_protected(text):
        if is_protected:
            protected += 1
            pieces.append(chunk)
            continue
        cleaned, chunk_hits = clean_segment(chunk)
        hits.extend(chunk_hits)
        pieces.append(cleaned)
    text = "".join(pieces)
    if report:
        return text, {
            "slop_hits": hits,
            "slop_count": len(hits),
            "chars_before": len(before),
            "chars_after": len(text),
            "protected_spans": protected,
        }
    return text


def _write_utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def main():
    _write_utf8_stdout()
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        sys.exit(1 if len(sys.argv) < 2 else 0)

    path = Path(sys.argv[1])
    report = "--report" in sys.argv
    show_diff = "--diff" in sys.argv
    check = "--check" in sys.argv
    out = None
    if "-o" in sys.argv:
        i = sys.argv.index("-o")
        if i + 1 >= len(sys.argv):
            print("ERROR: -o needs an output path")
            sys.exit(2)
        out = Path(sys.argv[i + 1])

    before = load(path)
    clean, info = humanize(before, report=True)
    changed = clean != before

    if check:
        print(f"{'would change' if changed else 'clean'}: {path}")
        sys.exit(1 if changed else 0)

    if out:
        out.write_text(clean, encoding="utf-8")
    if report:
        print(f"Slop hits: {info['slop_count']} -> {info['slop_hits'][:10]}")
        print(f"Chars: {info['chars_before']} -> {info['chars_after']}")
        print(f"Protected spans kept verbatim: {info['protected_spans']}")
        if out:
            print(f"Wrote {out}")
    if show_diff:
        diff = difflib.unified_diff(
            before.splitlines(keepends=True), clean.splitlines(keepends=True),
            fromfile=str(path), tofile=str(out or "humanized"),
        )
        text = "".join(diff)
        sys.stdout.write(text)
        if not changed:
            print("no changes")
    elif not out and not report:
        print(clean)


if __name__ == "__main__":
    main()
