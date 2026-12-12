"""Nodeweave expression language (DECISIONS.md, D1).

Two features, both pure Python with zero dependencies, never eval():

1. Templates:   "Summarize: {{nodes.fetch.output.body}}"
   - only dot-paths inside {{ }}
   - a value that is exactly one {{...}} keeps the resolved type
   - mixed text interpolates as a string (dicts/lists as JSON)

2. Conditions (logic.if):  nodes.summarize.output.text contains 'urgent' and trigger.priority > 2
   tokenizer -> recursive-descent parser -> AST (tuples) -> evaluator
"""
from __future__ import annotations

import json
import re
from typing import Any

MAX_EXPR_LEN = 1024
MAX_DEPTH = 32
ROOTS = ("nodes", "trigger")


class ExpressionError(Exception):
    """User-facing error: bad syntax, missing path, type mismatch."""


# --------------------------------------------------------------------------- paths

_SEGMENT = r"[A-Za-z_][A-Za-z0-9_]*|\d+"
PATH_RE = re.compile(rf"(?:{'|'.join(ROOTS)})(?:\.(?:{_SEGMENT}))*")
_MISSING = object()


def resolve_path(path: str, ctx: dict, *, missing_ok: bool = False) -> Any:
    parts = path.split(".")
    if parts[0] not in ROOTS:
        raise ExpressionError(f"path must start with one of {ROOTS}: {path}")
    cur: Any = ctx
    for p in parts:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            if missing_ok:
                return _MISSING
            raise ExpressionError(f"path not found: {path}")
    return cur


# --------------------------------------------------------------------------- templates

TEMPLATE_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_WHOLE_RE = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")


def _check_path(raw: str) -> str:
    if not PATH_RE.fullmatch(raw):
        raise ExpressionError(f"invalid template path: {raw!r}")
    return raw


def render(value: Any, ctx: dict) -> Any:
    """Resolve every {{path}} in strings, recursing through dicts and lists."""
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    if not isinstance(value, str):
        return value
    whole = _WHOLE_RE.match(value)
    if whole:
        return resolve_path(_check_path(whole.group(1)), ctx)

    def sub(m: re.Match) -> str:
        v = resolve_path(_check_path(m.group(1)), ctx)
        if isinstance(v, str):
            return v
        return json.dumps(v)

    return TEMPLATE_RE.sub(sub, value)


def template_refs(value: Any) -> set[str]:
    """All node ids referenced as {{nodes.<id>...}} anywhere in a config value."""
    out: set[str] = set()
    if isinstance(value, dict):
        for v in value.values():
            out |= template_refs(v)
    elif isinstance(value, list):
        for v in value:
            out |= template_refs(v)
    elif isinstance(value, str):
        for m in TEMPLATE_RE.finditer(value):
            parts = m.group(1).strip().split(".")
            if parts[0] == "nodes" and len(parts) > 1:
                out.add(parts[1])
    return out


# --------------------------------------------------------------------------- tokenizer

KEYWORDS = {"and", "or", "not", "contains", "in", "exists", "true", "false", "null"}
_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>-?\d+(?:\.\d+)?)
  | (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
  | (?P<op>==|!=|<=|>=|<|>|\(|\)|\[|\]|,)
  | (?P<word>[A-Za-z_][A-Za-z0-9_]*(?:\.(?:[A-Za-z_][A-Za-z0-9_]*|\d+))*)
    """,
    re.VERBOSE,
)


def tokenize(src: str) -> list[tuple[str, Any]]:
    if len(src) > MAX_EXPR_LEN:
        raise ExpressionError(f"expression longer than {MAX_EXPR_LEN} chars")
    pos, toks = 0, []
    while pos < len(src):
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise ExpressionError(f"unexpected character at {pos}: {src[pos]!r}")
        pos = m.end()
        kind = m.lastgroup
        text = m.group()
        if kind == "ws":
            continue
        if kind == "num":
            toks.append(("lit", float(text) if "." in text else int(text)))
        elif kind == "str":
            toks.append(("lit", re.sub(r"\\(.)", r"\1", text[1:-1])))
        elif kind == "op":
            toks.append(("op", text))
        else:
            if text in ("true", "false"):
                toks.append(("lit", text == "true"))
            elif text == "null":
                toks.append(("lit", None))
            elif text in KEYWORDS:
                toks.append(("kw", text))
            elif PATH_RE.fullmatch(text):
                toks.append(("path", text))
            else:
                raise ExpressionError(f"unknown identifier {text!r} (paths start with nodes. or trigger.)")
    toks.append(("eof", None))
    return toks


# --------------------------------------------------------------------------- parser
# AST nodes are tuples: ("lit", v) ("path", p) ("list", [..]) ("not", a) ("and", a, b)
# ("or", a, b) ("cmp", op, a, b) ("exists", path)

COMPARE_OPS = {"==", "!=", "<", "<=", ">", ">="}


class _Parser:
    def __init__(self, toks):
        self.toks, self.i, self.depth = toks, 0, 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, kind, val=None):
        t = self.next()
        if t[0] != kind or (val is not None and t[1] != val):
            raise ExpressionError(f"expected {val or kind}, got {t[1]!r}")
        return t

    def _enter(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExpressionError(f"expression nested deeper than {MAX_DEPTH}")

    def parse(self):
        node = self.or_()
        if self.peek()[0] != "eof":
            raise ExpressionError(f"unexpected token {self.peek()[1]!r}")
        return node

    def or_(self):
        self._enter()
        node = self.and_()
        while self.peek() == ("kw", "or"):
            self.next()
            node = ("or", node, self.and_())
        self.depth -= 1
        return node

    def and_(self):
        node = self.not_()
        while self.peek() == ("kw", "and"):
            self.next()
            node = ("and", node, self.not_())
        return node

    def not_(self):
        if self.peek() == ("kw", "not"):
            self.next()
            self._enter()
            node = ("not", self.not_())
            self.depth -= 1
            return node
        return self.cmp()

    def cmp(self):
        left = self.primary()
        t = self.peek()
        if t == ("kw", "exists"):
            self.next()
            if left[0] != "path":
                raise ExpressionError("'exists' needs a path on its left")
            return ("exists", left[1])
        if (t[0] == "op" and t[1] in COMPARE_OPS) or t in (("kw", "contains"), ("kw", "in")):
            self.next()
            return ("cmp", t[1], left, self.primary())
        return left

    def primary(self):
        t = self.next()
        if t[0] in ("lit", "path"):
            return t
        if t == ("op", "("):
            node = self.or_()
            self.expect("op", ")")
            return node
        if t == ("op", "["):
            items = []
            if self.peek() != ("op", "]"):
                while True:
                    items.append(self.expect("lit")[1])
                    if self.peek() == ("op", ","):
                        self.next()
                        continue
                    break
            self.expect("op", "]")
            return ("list", items)
        raise ExpressionError(f"unexpected token {t[1]!r}")


def parse(src: str):
    return _Parser(tokenize(src)).parse()


# --------------------------------------------------------------------------- evaluator

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _eval(node, ctx):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "list":
        return list(node[1])
    if kind == "path":
        return resolve_path(node[1], ctx)
    if kind == "exists":
        return resolve_path(node[1], ctx, missing_ok=True) is not _MISSING
    if kind == "not":
        return not _truthy(_eval(node[1], ctx))
    if kind == "and":
        return _truthy(_eval(node[1], ctx)) and _truthy(_eval(node[2], ctx))
    if kind == "or":
        return _truthy(_eval(node[1], ctx)) or _truthy(_eval(node[2], ctx))
    if kind == "cmp":
        op, a, b = node[1], _eval(node[2], ctx), _eval(node[3], ctx)
        if op == "==":
            if isinstance(a, bool) or isinstance(b, bool):
                return type(a) is type(b) and a == b  # true != 1
            return a == b
        if op == "!=":
            return not _eval(("cmp", "==", node[2], node[3]), ctx)
        if op in ("<", "<=", ">", ">="):
            if not ((_is_num(a) and _is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
                raise ExpressionError(f"cannot compare {type(a).__name__} {op} {type(b).__name__}")
            return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        if op == "contains":
            return _contains(a, b)
        if op == "in":
            return _contains(b, a)
    raise ExpressionError(f"bad node {kind}")


def _contains(container, item):
    if isinstance(container, str) and isinstance(item, str):
        return item in container
    if isinstance(container, list):
        return item in container
    if isinstance(container, dict) and isinstance(item, str):
        return item in container
    raise ExpressionError(f"'contains' not supported for {type(container).__name__}")


def _truthy(v):
    return bool(v)


def evaluate(src: str, ctx: dict) -> bool:
    return _truthy(_eval(parse(src), ctx))


def expression_refs(src: str) -> set[str]:
    """Node ids referenced by a condition, for publish-time validation."""
    out = set()
    for kind, val in tokenize(src):
        if kind == "path":
            parts = val.split(".")
            if parts[0] == "nodes" and len(parts) > 1:
                out.add(parts[1])
    return out
