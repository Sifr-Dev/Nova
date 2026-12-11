"""Golden normalization and disguise transforms (CR-NOR / CR-DIS).

Normalization is a deterministic, idempotent pipeline applied to BOTH
the candidate's output and the stored golden, so a difference that the
pipeline erases is by definition not a conformance difference.
Disguise transforms are semantics-preserving textual rewrites of a
fixture; the verdict and primary diagnostic code must be invariant
under every transform (SPEC-0001 Gate0).
"""
from __future__ import annotations

import re
from pathlib import Path

# --------------------------------------------------------------------------
# scanner: split Nova source into code / literal (string+char) / comment

def _scan(text: str) -> list[tuple[str, str]]:
    """Segment source into (kind, text); kind in code|literal|comment.

    A whole string literal (including interpolation holes and nested
    literals inside holes) is one literal segment, as is a char
    literal.  Comment text excludes the terminating newline.
    """
    segs: list[tuple[str, str]] = []
    buf: list[str] = []

    def flush(kind: str) -> None:
        if buf:
            segs.append((kind, "".join(buf)))
            buf.clear()

    # frame: [kind, brace_depth]  kind in code|interp|str|char
    stack: list[list] = [["code", 0]]
    i, n = 0, len(text)
    while i < n:
        frame_kind, depth = stack[-1]
        c = text[i]
        two = text[i : i + 2]
        if frame_kind == "str":
            if c == "\\" and i + 1 < n:
                buf.append(two)
                i += 2
            elif two == "{{" or two == "}}":
                buf.append(two)
                i += 2
            elif c == "{":
                buf.append(c)
                stack.append(["interp", 0])
                i += 1
            elif c == '"':
                buf.append(c)
                flush("literal")
                stack.pop()
                i += 1
            else:
                buf.append(c)
                i += 1
            continue
        if frame_kind == "char":
            buf.append(c)
            i += 1
            if c == "\\" and i < n:
                buf.append(text[i])
                i += 1
            elif c == "'":
                flush("literal")
                stack.pop()
            continue
        # code or interp-hole code
        if two == "//" and frame_kind == "code":
            flush("code")
            j = text.find("\n", i)
            if j == -1:
                j = n
            segs.append(("comment", text[i:j]))
            i = j
            continue
        if c == '"':
            flush("code" if frame_kind == "code" else "literal")
            buf.append(c)
            stack.append(["str", 0])
            i += 1
            continue
        if c == "'":
            flush("code" if frame_kind == "code" else "literal")
            buf.append(c)
            stack.append(["char", 0])
            i += 1
            continue
        if frame_kind == "interp":
            if c == "{":
                stack[-1][1] += 1
            elif c == "}":
                if depth == 0:
                    buf.append(c)
                    flush("literal")
                    stack.pop()
                    i += 1
                    continue
                stack[-1][1] -= 1
        buf.append(c)
        i += 1
    kind = "code" if stack[-1][0] == "code" else "literal"
    # trailing buffer belongs to whatever frame text it accumulated;
    # segmentation only needs literal-vs-rest fidelity for transforms,
    # and unterminated literals report as literal.
    if stack[-1][0] in ("str", "char", "interp"):
        kind = "literal"
    flush(kind)
    return segs


def literal_segments(text: str) -> list[str]:
    return [t for k, t in _scan(text) if k == "literal"]


# --------------------------------------------------------------------------
# disguise transforms (operate on str; bom/crlf applied at bytes layer)

def strip_comments(text: str) -> str:
    return "".join(t if k != "comment" else "" for k, t in _scan(text))


def collapse_ws(text: str) -> str:
    """Collapse horizontal whitespace runs outside literals to one
    space, strip comments, strip trailing whitespace per line."""
    out: list[str] = []
    for kind, seg in _scan(text):
        if kind == "comment":
            continue
        if kind == "literal":
            out.append(seg)
        else:
            out.append(re.sub(r"[ \t]+", " ", seg))
    joined = "".join(out)
    lines = [ln.rstrip(" \t") for ln in joined.split("\n")]
    return "\n".join(lines)


def disguise_bytes(name: str, raw: bytes) -> bytes:
    """Apply one named disguise transform to fixture bytes."""
    if name == "crlf":
        return raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if name == "bom":
        return b"\xef\xbb\xbf" + raw.lstrip(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    if name == "comments":
        out = strip_comments(text)
    elif name == "ws":
        out = collapse_ws(text)
    elif name == "blank":
        out = "\n\n" + text.strip("\n") + "\n\n"
    elif name == "rename-file":
        out = text  # filename-only disguise; handled by the runner
    else:
        raise ValueError(f"unknown disguise variant: {name}")
    if not out.endswith("\n"):
        out += "\n"
    return out.encode("utf-8")


KNOWN_VARIANTS = ("blank", "bom", "comments", "crlf", "rename-file", "ws")

# --------------------------------------------------------------------------
# golden normalization (CR-NOR)

_RE_ISO_TS = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?"
    r"(?:[Zz]|[+-]\d{2}:?\d{2})?\b")
_RE_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_RE_LABELED_EPOCH = re.compile(
    r"\b(ts|timestamp|time)([=:])\d{9,}(?:\.\d+)?", re.IGNORECASE)
_RE_BRACKET_EPOCH = re.compile(r"\[\d{10}(?:\.\d+)?\]")
_RE_DURATION = re.compile(
    r"\b(duration|elapsed|took|runtime)([=:\s]+)\d+(?:\.\d+)?\s*"
    r"(?:ms|us|µs|ns|s)\b", re.IGNORECASE)
_RE_PID = re.compile(r"\b(pid)([=:])\d+", re.IGNORECASE)
_RE_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_RE_ADDR = re.compile(r"\b0x[0-9a-fA-F]{6,}\b")
_RE_FILE_URI = re.compile(r"file://[^\s'\"]*")
_RE_WIN_ABS = re.compile(r"[A-Za-z]:\\[^\s'\"]*")
_RE_UNIX_ABS = re.compile(
    r"/(?:home|Users|tmp|var|private|opt|srv|mnt|workspace|workspaces|"
    r"runner|github|root)/[^\s:'\")\[\]]*")
_RE_TMP = re.compile(
    r"(?:/tmp/|/var/folders/[^/\s'\"]+/|"
    r"[A-Za-z]:\\(?:Users\\[^\\]+\\AppData\\Local\\Temp|Windows\\Temp)\\"
    r"|/private/tmp/)[^\s:'\")]+", re.IGNORECASE)


def _basename(posixish: str) -> str:
    parts = [p for p in re.split(r"[/\\]", posixish) if p]
    # drop a trailing :line:col diagnostic suffix fragment if present
    return parts[-1] if parts else ""


def normalize_path_str(path: str, roots=()) -> str:
    """Neutralize one path string: repo-root-relative when under a
    known root, else <TMP>/<base> or <PATH>/<base>. Separators -> /."""
    p = path.strip()
    if p.startswith("file://"):
        p = p[len("file://"):]
    for root in sorted((str(r) for r in roots if str(r)), key=len, reverse=True):
        for variant in {root, root.replace("/", "\\"),
                        root.replace("\\", "/")}:
            v = variant.rstrip("/\\")
            if p == v or p.startswith(v + "/") or p.startswith(v + "\\"):
                return p[len(v):].lstrip("/\\").replace("\\", "/")
    if re.search(r"/tmp/|\\Temp\\|/var/folders/|/private/tmp/", p, re.I):
        return "<TMP>/" + _basename(p) if _basename(p) else "<TMP>"
    return "<PATH>/" + _basename(p) if _basename(p) else "<PATH>"


def normalize_text(text: str, roots=()) -> str:
    """CR-NOR pipeline. Idempotent: normalize(normalize(x)) == normalize(x)."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "surrogateescape")
    s = text.replace("\r\n", "\n").replace("\r", "\n")

    def _path_repl(m: re.Match) -> str:
        return normalize_path_str(m.group(0), roots)

    s = _RE_FILE_URI.sub(_path_repl, s)
    s = _RE_TMP.sub(_path_repl, s)
    root_strs = [str(r) for r in roots if str(r)]

    def _root_repl(text_in: str) -> str:
        for root in sorted(root_strs, key=len, reverse=True):
            for variant in {root.rstrip("/\\"),
                            root.rstrip("/\\").replace("/", "\\")}:
                text_in = text_in.replace(variant + "\\", "")
                text_in = text_in.replace(variant + "/", "")
                text_in = text_in.replace(variant, "")
        return text_in

    s = _root_repl(s)
    s = _RE_WIN_ABS.sub(_path_repl, s)
    s = _RE_UNIX_ABS.sub(_path_repl, s)

    s = _RE_LABELED_EPOCH.sub(lambda m: f"{m.group(1)}{m.group(2)}<TS>", s)
    s = _RE_BRACKET_EPOCH.sub("[<TS>]", s)
    s = _RE_ISO_TS.sub("<TS>", s)
    s = _RE_DATE.sub("<TS>", s)
    s = _RE_DURATION.sub(lambda m: f"{m.group(1)}{m.group(2)}<DUR>", s)
    s = _RE_PID.sub(lambda m: f"{m.group(1)}{m.group(2)}<PID>", s)
    s = _RE_UUID.sub("<UUID>", s)
    s = _RE_ADDR.sub("<ADDR>", s)

    lines = [ln.rstrip(" \t") for ln in s.split("\n")]
    s = "\n".join(lines)
    if s.strip("\n") == "":
        return "\n".join(s.split("\n")).strip("\n") and s or ""
    return s.rstrip("\n") + "\n"
