"""Lexer for the Nova oracle subset: ints, bool, strings, idents, operators.

Non-goals (skeleton): byte literals, floats.
String literals decode \\n \\r \\t \\\\ \\" \\0 \\' and \\u{...} only.
Interpolation holes ``{expr}`` are lexed as raw hole-source parts on the
STRING token (``Token.value`` is a part list when a hole is present, a
plain str otherwise); ``{{``/``}}`` are literal braces (TX-INTERP).
Char literals become one-scalar STRING tokens (the oracle's ``char``
representation is a 1-codepoint str).  Byte literals ``b"..."`` become
BYTES tokens (ASCII + ``\\xNN`` escapes only, no interpolation; TX-OWN).

Identifiers follow GRAMMAR.md section 2.2: strict Unicode 17.0.0
XID_Start/XID_Continue from the generated tables in
``unicode17_ranges.py`` (Perl 17.0.0 UCD; see tools/gen_unicode17_xid_ranges.pl),
plus the Nova leading-'_' extension (strict XID_Start excludes '_', but
``_x1`` and the ``_`` pattern have always lexed), ASCII digits only in
integer literals, at most 255 UTF-8 bytes, and NFC identity: the token
text is ``unicodedata.normalize("NFC", word)``, so a decomposed spelling
(``e`` + U+0301) and its composed form (U+00E9) are the same identifier
downstream ("compared by NFC identity"). Python's unicodedata here is
Unicode 16.0.0, one version behind the 17.0.0 XID tables; normalization
is stable for already-assigned characters, so any NFC divergence is
confined to characters first assigned in 17.0.0 -- and an exhaustive
Perl check over all 4,803 Present_In=17.0 codepoints shows none has a
canonical decomposition, so NFC(16) agrees with NFC(17) on every XID
identifier in practice. (The nova-lexer crate instead rejects non-NFC
identifiers outright, LEX004; the oracle folds, per GRAMMAR.)
"""
from __future__ import annotations
import bisect
import unicodedata
from dataclasses import dataclass

try:
    from .unicode17_ranges import XID_CONTINUE_RANGES, XID_START_RANGES
except ImportError:  # loaded without package context (e.g. by file path)
    from unicode17_ranges import XID_CONTINUE_RANGES, XID_START_RANGES


class ParseError(Exception):
    """Static (compile-time) error. CLI exit code 2. Not a trap."""
    def __init__(self, message: str, line: int = 1, col: int = 1):
        super().__init__(f"{line}:{col}: {message}")
        self.message, self.line, self.col = message, line, col


@dataclass
class Token:
    kind: str  # 'INT'|'STRING'|'IDENT'|'EOF' or the literal symbol text
    text: str
    line: int
    col: int
    value: object = None  # int magnitude for INT, decoded str for STRING


KEYWORDS = {"fn", "let", "mut", "if", "else", "while", "for", "in",
            "return", "break", "continue",
            # Model B (GRAMMAR.md section 6 reserved words) + module visibility.
            "scope", "spawn", "select", "shield", "defer", "pub",
            # Composite decls + match (GRAMMAR.md sections 3.4, 5.1).
            "struct", "enum", "match", "when", "fail", "where",
            # Traits/impls (GRAMMAR.md section 3.5) + projection `as`.
            # `self`/`Self`/`dyn` stay contextual IDENTs (GRAMMAR §2.2).
            "trait", "impl", "type", "const", "as"}
_SINGLE = set("+-*/%<>=!(){}[];,.:?&|@")
# `<<` / `>>` are single tokens in expression position (GRAMMAR.md §2.4/§5).
# The parser splits a `>>` token back into two `>` closers inside nested
# type-argument lists (GRAMMAR.md §1), where it is not a shift.
_MULTI = ("==", "!=", "<=", ">=", "&&", "||", "->", "::", "=>", "<<", ">>", "..=", "..")

_XID_START_LOS = [lo for lo, _ in XID_START_RANGES]
_XID_CONTINUE_LOS = [lo for lo, _ in XID_CONTINUE_RANGES]


def _in_ranges(ranges, los, cp: int) -> bool:
    i = bisect.bisect_right(los, cp) - 1
    return i >= 0 and cp <= ranges[i][1]


def is_xid_start_strict(ch: str) -> bool:
    """Strict Unicode 17.0.0 XID_Start (no Nova '_' extension)."""
    return _in_ranges(XID_START_RANGES, _XID_START_LOS, ord(ch))


def is_xid_start(ch: str) -> bool:
    """Nova identifier start: strict XID_Start plus '_'."""
    return ch == "_" or is_xid_start_strict(ch)


def is_xid_continue(ch: str) -> bool:
    """Unicode 17.0.0 XID_Continue (already includes '_')."""
    return _in_ranges(XID_CONTINUE_RANGES, _XID_CONTINUE_LOS, ord(ch))


def tokenize(source: str) -> list[Token]:
    source = source.lstrip("\ufeff")  # BOM strip (SPEC-0001 Unicode row)
    toks: list[Token] = []
    i, line, col, n = 0, 1, 1, len(source)

    def err(msg, ln=line, cl=col):
        raise ParseError(msg, ln, cl)

    def advance(k=1):
        nonlocal i, line, col
        for _ in range(k):
            if i < n and source[i] == "\n":
                line, col = line + 1, 1
            else:
                col += 1
            i += 1

    def decode_escape(ln, cl):
        """At '\\': consume one escape, return its decoded text."""
        advance()  # backslash
        if i >= n: err("unterminated escape", ln, cl)
        e = source[i]; advance()
        simple = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"',
                  "0": "\0", "'": "'"}
        if e in simple: return simple[e]
        if e == "u":
            if i >= n or source[i] != "{": err("expected '{' after \\u", ln, cl)
            advance(); hexd = ""
            while i < n and source[i] != "}":
                hexd += source[i]; advance()
            if i >= n: err("unterminated \\u{...}", ln, cl)
            advance()
            if not (1 <= len(hexd) <= 6):
                err("\\u{...} needs 1..6 hex digits", ln, cl)
            try: return chr(int(hexd, 16))
            except (ValueError, OverflowError): err(f"bad code point \\u{{{hexd}}}", ln, cl)
        err(f"unknown escape \\{e}", ln, cl)

    def skip_escape_raw():
        """At '\\' inside a skipped literal: consume the escape raw."""
        advance()  # backslash
        if i >= n: return
        e = source[i]; advance()
        if e == "u" and i < n and source[i] == "{":
            while i < n and source[i] != "}": advance()
            if i < n: advance()  # closing brace

    def skip_string_raw(ln, cl):
        """At '\"' inside an interpolation hole: consume the whole nested
        string literal (its own holes included, recursively)."""
        advance()  # opening quote
        while True:
            if i >= n or source[i] == "\n":
                err("unterminated string literal", ln, cl)
            c = source[i]
            if c == '"': advance(); return
            if c == "\\": skip_escape_raw(); continue
            if c == "{":
                if i + 1 < n and source[i + 1] == "{": advance(2); continue
                skip_hole_raw(ln, cl); continue
            if c == "}" and i + 1 < n and source[i + 1] == "}":
                advance(2); continue
            advance()

    def skip_char_raw(ln, cl):
        """At '\\'' inside an interpolation hole: consume the char literal."""
        advance()  # opening quote
        while True:
            if i >= n or source[i] == "\n":
                err("unterminated char literal", ln, cl)
            c = source[i]
            if c == "\\": skip_escape_raw(); continue
            advance()
            if c == "'": return

    def skip_hole_raw(ln, cl):
        """At '{' of an interpolation hole: consume through the matching
        '}' at depth 0 (nested strings/chars/braces respected)."""
        advance()  # '{'
        depth = 0
        while True:
            if i >= n or source[i] == "\n":
                err("unterminated interpolation hole", ln, cl)
            c = source[i]
            if c == '"': skip_string_raw(ln, cl); continue
            if c == "'": skip_char_raw(ln, cl); continue
            if c == "{": depth += 1; advance(); continue
            if c == "}":
                advance()
                if depth == 0: return
                depth -= 1; continue
            advance()

    while i < n:
        ch = source[i]
        if ch in " \t\r\n":
            advance(); continue
        ln, cl = line, col
        two = source[i:i+2]
        if two == "//":
            while i < n and source[i] != "\n": advance()
            continue
        if two == "/*":
            advance(2)
            while i < n and source[i:i+2] != "*/": advance()
            if i >= n: err("unterminated block comment", ln, cl)
            advance(2); continue
        if ch == "b" and i + 1 < n and source[i + 1] == '"':  # byte literal `b"..."` (TX-OWN: ASCII + \xNN escapes, no interpolation)
            advance()  # 'b'
            data = bytearray()
            advance()  # opening quote
            while True:
                if i >= n or source[i] == "\n": err("unterminated byte string literal", ln, cl)
                c = source[i]
                if c == '"': advance(); break
                if c == "\\":
                    advance()  # backslash
                    if i >= n: err("unterminated escape", ln, cl)
                    e = source[i]; advance()
                    simple = {"n": 10, "r": 13, "t": 9, "\\": 92, '"': 34, "0": 0, "'": 39}
                    if e in simple: data.append(simple[e]); continue
                    if e == "x":
                        hexd = source[i:i + 2]
                        if len(hexd) != 2 or any(h not in "0123456789abcdefABCDEF" for h in hexd):
                            err("byte literal \\x escape needs two hex digits", ln, cl)
                        advance(2); data.append(int(hexd, 16)); continue
                    err(f"unknown escape \\{e} in byte literal", ln, cl)
                if ord(c) > 127: err("byte literal must be ASCII (use \\xNN escapes)", ln, cl)
                data.append(ord(c)); advance()
            toks.append(Token("BYTES", "", ln, cl, bytes(data)))
            continue
        if is_xid_start(ch):  # ident / keyword (Unicode 17.0.0 XID, see above)
            j = i
            while i < n and is_xid_continue(source[i]): advance()
            word = source[j:i]
            if len(word.encode("utf-8")) > 255:
                err("identifier exceeds 255 bytes", ln, cl)
            word = unicodedata.normalize("NFC", word)  # NFC identity (GRAMMAR §2.2)
            toks.append(Token(word if word in KEYWORDS else "IDENT", word, ln, cl))
            continue
        if "0" <= ch <= "9":  # ASCII digits only (non-ASCII Nd cannot start a literal)
            j = i
            if two in ("0x", "0o", "0b"):
                advance(2)
                valid = "0123456789abcdefABCDEF_" if two == "0x" else (
                    "01234567_" if two == "0o" else "01_")
                start = i
                while i < n and source[i] in valid: advance()
                digits = source[start:i]
                if not digits or digits.startswith("_") or digits.endswith("_") \
                        or "__" in digits:
                    err(f"malformed integer literal {source[j:i]!r}", ln, cl)
                base = {"0x": 16, "0o": 8, "0b": 2}[two]
                toks.append(Token("INT", source[j:i], ln, cl,
                                  int(digits.replace("_", ""), base)))
                continue
            while i < n and (("0" <= source[i] <= "9") or source[i] == "_"): advance()
            raw = source[j:i]
            if raw.endswith("_") or "__" in raw:
                err(f"malformed integer literal {raw!r}", ln, cl)
            toks.append(Token("INT", raw, ln, cl, int(raw.replace("_", ""))))
            continue
        if ch == '"':
            advance()
            parts: list = []       # str segments and ("hole", source) tuples
            cur: list[str] = []
            has_hole = False
            while True:
                if i >= n or source[i] == "\n": err("unterminated string literal", ln, cl)
                c = source[i]
                if c == '"': advance(); break
                if c == "\\":
                    cur.append(decode_escape(ln, cl)); continue
                if c == "{":
                    if i + 1 < n and source[i + 1] == "{":
                        cur.append("{"); advance(2); continue
                    has_hole = True
                    if cur: parts.append("".join(cur)); cur = []
                    hole_start = i + 1
                    skip_hole_raw(ln, cl)  # ends just past the matching '}'
                    hole_src = source[hole_start:i - 1]
                    if not hole_src.strip():
                        err("empty interpolation hole {} is not allowed", ln, cl)
                    parts.append(("hole", hole_src))
                    continue
                if c == "}":
                    if i + 1 < n and source[i + 1] == "}":
                        cur.append("}"); advance(2); continue
                    err("unmatched '}' in string literal (use '}}' for a literal brace)",
                        ln, cl)
                cur.append(c); advance()
            if has_hole:
                if cur: parts.append("".join(cur))
                value = parts
            else:
                value = "".join(cur)
            toks.append(Token("STRING", "", ln, cl, value))
            continue
        if ch == "'":  # char literal: one scalar (or escape), as a 1-char STRING
            advance()
            if i >= n or source[i] == "\n": err("unterminated char literal", ln, cl)
            if source[i] == "'": err("empty char literal ''", ln, cl)
            if source[i] == "\\":
                scalar = decode_escape(ln, cl)
            else:
                scalar = source[i]; advance()
            if i >= n or source[i] != "'":
                err("char literal must contain exactly one scalar", ln, cl)
            advance()
            toks.append(Token("STRING", "", ln, cl, scalar))
            continue
        if source[i:i + 3] == "..=":  # 3-char op must win over the ".." prefix
            toks.append(Token("..=", "..=", ln, cl)); advance(3); continue
        if two in _MULTI:
            toks.append(Token(two, two, ln, cl)); advance(2); continue
        if ch in _SINGLE:
            toks.append(Token(ch, ch, ln, cl)); advance(); continue
        err(f"unexpected character {ch!r}", ln, cl)
    toks.append(Token("EOF", "", line, col))
    return toks
