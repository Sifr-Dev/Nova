"""Lexer for the checker subset (ints/strings/idents/operators of GRAMMAR.md
§2/§5, trimmed). Self-contained on purpose: the oracle lexer discards nothing
we need, but the checker must not depend on the interpreter package.

Statement termination is NOT handled here; see parser.py (SV201/SV203).
"""
from __future__ import annotations
from dataclasses import dataclass


class ParseError(Exception):
    """Static (compile-time) error. CLI exit code 2. Not a checker Diagnostic.

    `code` is the GRAMMAR.md §4 termination code where applicable:
    SV201 missing ';', SV202 empty ';', SV203 forbidden ';' after a block
    statement, SV205 any other expected-token / outside-subset error.
    """
    def __init__(self, message: str, line: int = 1, col: int = 1, code: str = "SV205"):
        super().__init__(f"{line}:{col}: {code}: {message}")
        self.message, self.line, self.col, self.code = message, line, col, code


@dataclass
class Token:
    kind: str  # 'INT'|'STRING'|'IDENT'|'EOF', a keyword, or the literal symbol
    text: str
    line: int
    col: int
    value: object = None  # int magnitude for INT, decoded str for STRING


KEYWORDS = {"fn", "let", "mut", "if", "else", "while", "return", "fail",
            "break", "continue", "true", "false", "scope", "spawn", "pub"}
_SINGLE = set("+-*/%<>=!(){}[];,.:?&")
# `<<` / `>>` are single tokens in expression position (GRAMMAR.md §2.4/§5);
# the parser splits `>>` into two `>` closers in nested type arguments (§1).
_MULTI = ("==", "!=", "<=", ">=", "&&", "||", "->", "::", "<<", ">>")


def tokenize(source: str) -> list[Token]:
    source = source.lstrip("\ufeff")  # BOM strip (SPEC-0001 Unicode row)
    toks: list[Token] = []
    i, line, col, n = 0, 1, 1, len(source)

    def err(msg, ln=line, cl=col, code="SV205"):
        raise ParseError(msg, ln, cl, code)

    def advance(k=1):
        nonlocal i, line, col
        for _ in range(k):
            if i < n and source[i] == "\n":
                line, col = line + 1, 1
            else:
                col += 1
            i += 1

    while i < n:
        ch = source[i]
        if ch in " \t\r\n":
            advance(); continue
        ln, cl = line, col
        two = source[i:i + 2]
        if two == "//":
            while i < n and source[i] != "\n":
                advance()
            continue
        if two == "/*":
            advance(2)
            while i < n and source[i:i + 2] != "*/":
                if i >= n:
                    err("unterminated block comment", ln, cl)
                advance()
            advance(2); continue
        if ch.isalpha() or ch == "_":
            j = i
            while i < n and (source[i].isalnum() or source[i] == "_"):
                advance()
            word = source[j:i]
            toks.append(Token(word if word in KEYWORDS else "IDENT", word, ln, cl))
            continue
        if ch.isdigit():
            j = i
            if two in ("0x", "0o", "0b"):
                advance(2)
                valid = "0123456789abcdefABCDEF_" if two == "0x" else (
                    "01234567_" if two == "0o" else "01_")
                start = i
                while i < n and source[i] in valid:
                    advance()
                digits = source[start:i]
                if not digits or digits.startswith("_") or digits.endswith("_") or "__" in digits:
                    err(f"malformed integer literal {source[j:i]!r}", ln, cl)
                base = {"0x": 16, "0o": 8, "0b": 2}[two]
                toks.append(Token("INT", source[j:i], ln, cl,
                                  int(digits.replace("_", ""), base)))
                continue
            while i < n and (source[i].isdigit() or source[i] == "_"):
                advance()
            raw = source[j:i]
            if raw.endswith("_") or "__" in raw:
                err(f"malformed integer literal {raw!r}", ln, cl)
            toks.append(Token("INT", raw, ln, cl, int(raw.replace("_", ""))))
            continue
        if ch == '"':
            advance()
            out: list[str] = []
            while True:
                if i >= n or source[i] == "\n":
                    err("unterminated string literal", ln, cl)
                c = source[i]
                if c == '"':
                    advance(); break
                if c == "\\":
                    advance()
                    if i >= n:
                        err("unterminated escape", ln, cl)
                    e = source[i]; advance()
                    simple = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "0": "\0"}
                    if e in simple:
                        out.append(simple[e])
                    elif e == "u":
                        if i >= n or source[i] != "{":
                            err("expected '{' after \\u", ln, cl)
                        advance(); hexd = ""
                        while i < n and source[i] != "}":
                            hexd += source[i]; advance()
                        if i >= n:
                            err("unterminated \\u{...}", ln, cl)
                        advance()
                        if not (1 <= len(hexd) <= 6):
                            err("\\u{...} needs 1..6 hex digits", ln, cl)
                        try:
                            out.append(chr(int(hexd, 16)))
                        except (ValueError, OverflowError):
                            err(f"bad code point \\u{{{hexd}}}", ln, cl)
                    else:
                        err(f"unknown escape \\{e}", ln, cl)
                    continue
                out.append(c); advance()
            toks.append(Token("STRING", "", ln, cl, "".join(out)))
            continue
        if two in _MULTI:
            toks.append(Token(two, two, ln, cl)); advance(2); continue
        if ch in _SINGLE:
            toks.append(Token(ch, ch, ln, cl)); advance(); continue
        err(f"unexpected character {ch!r}", ln, cl)
    toks.append(Token("EOF", "", line, col))
    return toks
