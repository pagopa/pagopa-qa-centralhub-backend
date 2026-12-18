# ruff: noqa: E501, S112
"""Minimal HCL expression evaluator: enough of Terraform's language to resolve locals,
variables, ``format()``, ``templatefile()`` and conditionals statically.

Ported from the ``apim-map`` tool (``tools/hclexpr.py``) with one change: files are read from
a :class:`FileSet` (the files of a repository downloaded from GitHub) instead of the disk, and
a missing file is recorded so the collector can fetch it and evaluate again
(docs/ea-map/DESIGN-apim.md §4).
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable
from typing import Any

Node = tuple[Any, ...]


class Unknown:
    """A value that cannot be known statically."""

    def __init__(self, why: str = "?") -> None:
        self.why = why

    def __repr__(self) -> str:
        return f"<unknown {self.why}>"

    def __str__(self) -> str:
        return "${" + str(self.why) + "}"


class Computed(Unknown):
    """Attribute known only after apply (e.g. default_hostname of an app service)."""

    def __init__(self, rtype: str, rname: Any, attr: str) -> None:
        super().__init__(f"{rtype}.{attr}")
        self.rtype, self.rname, self.attr = rtype, rname, attr

    def __str__(self) -> str:
        return f"{{{{az:{self.rtype}:{self.rname}}}}}"


def is_unknown(v: Any) -> bool:
    return isinstance(v, Unknown)


class EvalError(Exception):
    pass


class FileSet:
    """Files of one repository (repo-relative posix paths → text), plus the paths that an
    evaluation asked for and did not find."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files
        self.missing: set[str] = set()

    def read(self, path: str) -> str | None:
        text = self.files.get(path)
        if text is None:
            self.missing.add(path)
        return text


class Rendered(str):
    """A string rendered from a file, remembering the file."""

    path: str

    def __new__(cls, text: str, path: str) -> Rendered:
        o = str.__new__(cls, text)
        o.path = path
        return o


# ---------------------------------------------------------------- parser

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]*")
_NUMBER = re.compile(r"\d+(\.\d+)?([eE][+-]?\d+)?")
_DIGITS = re.compile(r"\d+")


class Parser:
    PREC = [["||"], ["&&"], ["==", "!="], ["<=", ">=", "<", ">"], ["+", "-"], ["*", "/", "%"]]

    def __init__(self, src: str) -> None:
        self.s = src
        self.i = 0

    def ws(self) -> None:
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif s.startswith("#", self.i) or s.startswith("//", self.i):
                while self.i < len(s) and s[self.i] != "\n":
                    self.i += 1
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i)
                self.i = len(s) if j < 0 else j + 2
            else:
                break

    def peek(self, tok: str) -> bool:
        self.ws()
        return self.s.startswith(tok, self.i)

    def eat(self, tok: str) -> bool:
        if self.peek(tok):
            self.i += len(tok)
            return True
        return False

    def expect(self, tok: str) -> None:
        if not self.eat(tok):
            raise EvalError(f"expected {tok!r} at {self.i}: {self.s[self.i : self.i + 40]!r}")

    def ident(self) -> str | None:
        self.ws()
        m = _IDENT.match(self.s, self.i)
        if not m:
            return None
        self.i = m.end()
        return m.group(0)

    def parse(self) -> Node:
        e = self.expr()
        self.ws()
        if self.i != len(self.s):
            raise EvalError(f"trailing input at {self.i}: {self.s[self.i : self.i + 40]!r}")
        return e

    def expr(self) -> Node:
        cond = self.binop(0)
        if self.peek("?") and not self.peek("??"):
            self.expect("?")
            a = self.expr()
            self.expect(":")
            b = self.expr()
            return ("cond", cond, a, b)
        return cond

    def binop(self, lvl: int) -> Node:
        if lvl == len(self.PREC):
            return self.unary()
        left = self.binop(lvl + 1)
        while True:
            self.ws()
            op = None
            for o in self.PREC[lvl]:
                if self.s.startswith(o, self.i):
                    if o in ("<", ">") and self.s.startswith(o + "=", self.i):
                        continue
                    op = o
                    break
            if op is None:
                return left
            self.i += len(op)
            right = self.binop(lvl + 1)
            left = ("bin", op, left, right)

    def unary(self) -> Node:
        if self.eat("!"):
            return ("not", self.unary())
        if self.peek("-") and not self.peek("->"):
            self.expect("-")
            return ("neg", self.unary())
        return self.postfix(self.primary())

    def postfix(self, e: Node) -> Node:
        while True:
            if self.peek("..."):
                return e
            if self.peek("."):
                self.expect(".")
                if self.eat("*"):
                    e = ("splat", e)
                    continue
                self.ws()
                m = _DIGITS.match(self.s, self.i)
                if m:
                    self.i = m.end()
                    e = ("index", e, ("lit", int(m.group(0))))
                    continue
                name = self.ident()
                e = ("attr", e, name)
            elif self.peek("["):
                self.expect("[")
                if self.eat("*"):
                    self.expect("]")
                    e = ("splat", e)
                    continue
                idx = self.expr()
                self.expect("]")
                e = ("index", e, idx)
            else:
                return e

    def primary(self) -> Node:
        self.ws()
        s = self.s
        if self.i >= len(s):
            raise EvalError("unexpected end")
        c = s[self.i]
        if c == '"':
            return self.string()
        if s.startswith("<<", self.i):
            return self.heredoc()
        if c == "(":
            self.i += 1
            e = self.expr()
            self.expect(")")
            return e
        if c == "[":
            return self.tuple_()
        if c == "{":
            return self.object_()
        m = _NUMBER.match(s, self.i)
        if m:
            self.i = m.end()
            t = m.group(0)
            return ("lit", float(t) if ("." in t or "e" in t.lower()) else int(t))
        name = self.ident()
        if name is None:
            raise EvalError(f"unexpected {s[self.i : self.i + 30]!r}")
        if name == "true":
            return ("lit", True)
        if name == "false":
            return ("lit", False)
        if name == "null":
            return ("lit", None)
        if self.peek("("):
            self.expect("(")
            args: list[Node] = []
            while not self.eat(")"):
                args.append(self.expr())
                self.eat("...")
                self.eat(",")
            return ("call", name, args)
        return ("var", name)

    def tuple_(self) -> Node:
        self.expect("[")
        self.ws()
        save = self.i
        if self.ident() == "for":
            return self.for_expr("]")
        self.i = save
        items: list[Node] = []
        while not self.eat("]"):
            items.append(self.expr())
            self.eat(",")
        return ("tuple", items)

    def object_(self) -> Node:
        self.expect("{")
        self.ws()
        save = self.i
        if self.ident() == "for":
            return self.for_expr("}")
        self.i = save
        items: list[tuple[Node, Node]] = []
        while not self.eat("}"):
            self.ws()
            save = self.i
            k = self.ident()
            key: Node
            if k is not None and ((self.peek("=") and not self.peek("==")) or self.peek(":")):
                key = ("lit", k)
            else:
                self.i = save
                key = self.expr()
            if not self.eat("="):
                self.expect(":")
            v = self.expr()
            items.append((key, v))
            self.eat(",")
        return ("object", items)

    def for_expr(self, close: str) -> Node:
        n1 = self.ident()
        n2 = None
        if self.eat(","):
            n2 = self.ident()
        if self.ident() != "in":
            raise EvalError("for without in")
        coll = self.expr()
        self.expect(":")
        kexpr = self.expr()
        vexpr = None
        if close == "}":
            self.expect("=>")
            vexpr = self.expr()
            self.eat("...")
        cond = None
        self.ws()
        save = self.i
        if self.ident() == "if":
            cond = self.expr()
        else:
            self.i = save
        self.expect(close)
        return ("for", close, n1, n2, coll, kexpr, vexpr, cond)

    def heredoc(self) -> Node:
        m = re.compile(r"<<(-?)([A-Za-z_]+)\n").match(self.s, self.i)
        if not m:
            raise EvalError("bad heredoc")
        tag = m.group(2)
        end = re.compile(r"^\s*" + tag + r"\s*$", re.M).search(self.s, m.end())
        if not end:
            raise EvalError("unterminated heredoc")
        body = self.s[m.end() : end.start()]
        self.i = end.end()
        return ("tmpl", parse_template(body))

    def string(self) -> Node:
        self.expect('"')
        parts: list[Node] = []
        buf: list[str] = []
        s = self.s
        while True:
            if self.i >= len(s):
                raise EvalError("unterminated string")
            c = s[self.i]
            if c == '"':
                self.i += 1
                break
            if c == "\\":
                if self.i + 1 >= len(s):
                    raise EvalError("unterminated string")
                n = s[self.i + 1]
                buf.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\", "r": "\r"}.get(n, "\\" + n))
                self.i += 2
                continue
            if s.startswith("$${", self.i) or s.startswith("%%{", self.i):
                buf.append(s[self.i + 1 : self.i + 3])
                self.i += 3
                continue
            if s.startswith("${", self.i):
                if buf:
                    parts.append(("lit", "".join(buf)))
                    buf = []
                self.i += 2
                self.eat("~")
                e = self.expr()
                self.eat("~")
                self.expect("}")
                parts.append(e)
                continue
            if s.startswith("%{", self.i):
                # template directives inside quoted strings are rare: keep raw
                j = s.find("}", self.i)
                if j < 0:
                    raise EvalError("unterminated directive")
                buf.append(s[self.i : j + 1])
                self.i = j + 1
                continue
            buf.append(c)
            self.i += 1
        if buf:
            parts.append(("lit", "".join(buf)))
        return ("tmpl", parts)


def parse_template(text: str) -> list[Node]:
    """Parse a template file (policy XML etc): ``${expr}`` interpolations, plus
    ``%{if}``/``%{for}`` directives handled loosely."""
    parts: list[Node] = []
    i = 0
    buf: list[str] = []
    n = len(text)
    while i < n:
        if text.startswith("$${", i):
            buf.append("${")
            i += 3
            continue
        if text.startswith("%%{", i):
            buf.append("%{")
            i += 3
            continue
        if text.startswith("${", i):
            p = Parser(text)
            p.i = i + 2
            try:
                p.eat("~")
                e = p.expr()
                p.eat("~")
                p.expect("}")
            except EvalError:
                buf.append("${")
                i += 2
                continue
            if buf:
                parts.append(("lit", "".join(buf)))
                buf = []
            parts.append(e)
            i = p.i
            continue
        if text.startswith("%{", i):
            j = text.find("}", i)
            if j < 0:
                buf.append(text[i:])
                break
            parts.append(("directive", text[i + 2 : j].strip(" ~")))
            i = j + 1
            continue
        buf.append(text[i])
        i += 1
    if buf:
        parts.append(("lit", "".join(buf)))
    return parts


def parse_expr(src: str) -> Node:
    return Parser(src).parse()


# ---------------------------------------------------------------- evaluator


def to_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, dict | list):
        return json.dumps(v, default=str)
    return str(v)


_FMT_VERB = re.compile(r"%([-+# 0]*)(\d*)(?:\.(\d+))?([sdvqtfx%])")


def tf_format(fmt: str, *args: Any) -> Any:
    out: list[str] = []
    ai = 0
    i = 0
    while i < len(fmt):
        c = fmt[i]
        if c == "%" and i + 1 < len(fmt):
            m = _FMT_VERB.match(fmt, i)
            if m:
                verb = m.group(4)
                if verb == "%":
                    out.append("%")
                else:
                    a = args[ai] if ai < len(args) else ""
                    ai += 1
                    if is_unknown(a):
                        return a
                    out.append(json.dumps(to_str(a)) if verb == "q" else to_str(a))
                i = m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


class Env:
    """Evaluation scope: a root resolver for ``var``/``local``/``module``..., the directory
    files are relative to, and the extra names (``each``, ``count``, for-loop variables)."""

    def __init__(
        self,
        resolve_root: Callable[[str], Any],
        basedir: str,
        files: FileSet | None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.resolve_root = resolve_root
        self.basedir = basedir
        self.files = files
        self.extra = extra or {}

    def child(self, **kw: Any) -> Env:
        e = Env(self.resolve_root, self.basedir, self.files, dict(self.extra))
        e.extra.update(kw)
        return e


_BIN: dict[str, Callable[[Any, Any], Any]] = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "&&": lambda a, b: bool(a and b),
    "||": lambda a, b: bool(a or b),
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
    "/": lambda a, b: a / b,
    "%": lambda a, b: a % b,
}


def ev(node: Node, env: Env) -> Any:  # noqa: C901 - one branch per node type
    t = node[0]
    if t == "lit":
        return node[1]
    if t == "tmpl":
        parts = node[1]
        if len(parts) == 1 and parts[0][0] not in ("lit", "directive"):
            return ev(parts[0], env)
        return render_parts(parts, env)
    if t == "var":
        name = node[1]
        if name in env.extra:
            return env.extra[name]
        return env.resolve_root(name)
    if t == "attr":
        return get_attr(ev(node[1], env), node[2])
    if t == "index":
        base = ev(node[1], env)
        idx = ev(node[2], env)
        if hasattr(base, "get_index"):
            return base.get_index(idx)
        if hasattr(base, "get_attr") and not isinstance(base, dict | list):
            return base
        if is_unknown(base):
            return base
        if is_unknown(idx):
            return idx
        try:
            if isinstance(base, list):
                return base[int(idx)]
            if isinstance(base, dict):
                return base[idx if isinstance(idx, str) else to_str(idx)]
        except (KeyError, IndexError, ValueError, TypeError):
            return Unknown(f"index {idx}")
        return Unknown("index")
    if t == "splat":
        return ev(node[1], env)
    if t == "tuple":
        return [ev(x, env) for x in node[1]]
    if t == "object":
        return {to_str(ev(k, env)): ev(v, env) for k, v in node[1]}
    if t == "cond":
        c = ev(node[1], env)
        if is_unknown(c):
            return c
        return ev(node[2], env) if c else ev(node[3], env)
    if t == "not":
        v = ev(node[1], env)
        return v if is_unknown(v) else (not v)
    if t == "neg":
        v = ev(node[1], env)
        return v if is_unknown(v) else -v
    if t == "bin":
        op = node[1]
        a = ev(node[2], env)
        if op == "&&" and a is False:
            return False
        if op == "||" and a is True:
            return True
        b = ev(node[3], env)
        if is_unknown(a):
            return a
        if is_unknown(b):
            return b
        try:
            return _BIN[op](a, b)
        except (TypeError, ZeroDivisionError):
            return Unknown(op)
    if t == "for":
        _, close, n1, n2, collx, kx, vx, condx = node
        coll = ev(collx, env)
        if is_unknown(coll):
            return coll
        items = coll.items() if isinstance(coll, dict) else enumerate(coll or [])
        out_list: list[Any] = []
        out_map: dict[str, Any] = {}
        for k, v in items:
            sub = env.child(**({n1: k, n2: v} if n2 else {n1: v}))
            if condx is not None:
                c = ev(condx, sub)
                if is_unknown(c) or not c:
                    continue
            if close == "]":
                out_list.append(ev(kx, sub))
            else:
                out_map[to_str(ev(kx, sub))] = ev(vx, sub)
        return out_list if close == "]" else out_map
    if t == "call":
        return call(node[1], node[2], env)
    if t == "directive":
        return ""
    raise EvalError(f"bad node {t}")


def render_parts(parts: list[Node], env: Env) -> str:
    """Render template parts; ``%{ if }``/``else``/``endif`` are honoured, loops dropped."""
    out: list[str] = []
    stack: list[tuple[bool, bool]] = []
    active = True
    for p in parts:
        if p[0] == "directive":
            d = p[1]
            if d.startswith("if "):
                try:
                    c = ev(parse_expr(d[3:]), env)
                except Exception:  # noqa: BLE001 - an odd directive keeps the branch
                    c = Unknown("if")
                val = True if is_unknown(c) else bool(c)
                stack.append((active, val))
                active = active and val
            elif d == "else":
                if stack:
                    parent, val = stack[-1]
                    active = parent and not val
            elif d == "endif" and stack:
                active = stack.pop()[0]
            continue
        if not active:
            continue
        v = ev(p, env)
        out.append(str(v) if is_unknown(v) else to_str(v))
    return "".join(out)


def get_attr(base: Any, name: str) -> Any:
    if is_unknown(base):
        return base
    if isinstance(base, dict):
        return base[name] if name in base else Unknown(f"attr {name}")
    if isinstance(base, list):
        return [get_attr(x, name) for x in base]  # splat-like access on lists
    if hasattr(base, "get_attr"):
        return base.get_attr(name)
    return Unknown(f"attr {name}")


def _path(env: Env, p: Any) -> str:
    rel = to_str(p).replace("${path.module}", ".")
    return posixpath.normpath(posixpath.join(env.basedir, rel))


def _read(env: Env, path: Any) -> tuple[str, str | None]:
    fp = _path(env, path)
    return fp, env.files.read(fp) if env.files is not None else None


def call(name: str, argx: list[Node], env: Env) -> Any:
    if name == "try":
        for a in argx:
            try:
                v = ev(a, env)
            except Exception:  # noqa: BLE001 - try() swallows errors by definition
                continue
            if not is_unknown(v):
                return v
        return Unknown("try")
    if name == "can":
        try:
            v = ev(argx[0], env)
            return isinstance(v, Computed) or not is_unknown(v)
        except Exception:  # noqa: BLE001
            return False
    args = [ev(a, env) for a in argx]
    if name == "templatefile":
        path = args[0]
        if is_unknown(path):
            return path
        vars_ = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        fp, text = _read(env, path)
        if text is None:
            return Unknown(f"missing file {path}")
        tenv = Env(
            lambda n: vars_[n] if n in vars_ else Unknown(n),
            posixpath.dirname(fp),
            env.files,
        )
        try:
            return Rendered(render_parts(parse_template(text), tenv), fp)
        except Exception:  # noqa: BLE001 - fall back to plain substitution

            def sub(m: re.Match[str]) -> str:
                v = vars_.get(m.group(1))
                return to_str(v) if v is not None and not is_unknown(v) else m.group(0)

            return Rendered(re.sub(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}", sub, text), fp)
    if name == "file":
        if is_unknown(args[0]):
            return args[0]
        fp, text = _read(env, args[0])
        return Unknown(f"missing file {args[0]}") if text is None else Rendered(text, fp)
    if any(is_unknown(a) for a in args) and name not in (
        "coalesce",
        "merge",
        "concat",
        "lookup",
        "compact",
        "jsonencode",
    ):
        return next(a for a in args if is_unknown(a))
    fn = FUNCS.get(name)
    if fn is None:
        return Unknown(f"fn {name}")
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - an unsupported use is just unknown
        return Unknown(f"fn {name} failed")


def _lookup(m: Any, k: Any, *d: Any) -> Any:
    if isinstance(m, dict) and k in m:
        return m[k]
    return d[0] if d else Unknown(f"lookup {k}")


def _merge(*ms: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for m in ms:
        if isinstance(m, dict):
            out.update(m)
    return out


def _concat(*ls: Any) -> list[Any]:
    out: list[Any] = []
    for x in ls:
        if isinstance(x, list):
            out.extend(x)
    return out


def _replace(s: str, a: str, b: str) -> str:
    if a.startswith("/") and a.endswith("/"):
        return re.sub(a[1:-1], b.replace("$", "\\"), s)
    return s.replace(a, b)


def _regex(p: str, s: str) -> str:
    m = re.search(p, s)
    if m is None:
        raise ValueError("no match")
    return m.group(0)


FUNCS: dict[str, Callable[..., Any]] = {
    "format": tf_format,
    "replace": _replace,
    "lower": lambda s: s.lower(),
    "upper": lambda s: s.upper(),
    "join": lambda sep, xs: sep.join(to_str(x) for x in xs),
    "split": lambda sep, s: s.split(sep),
    "lookup": _lookup,
    "merge": _merge,
    "concat": _concat,
    "contains": lambda xs, v: v in xs,
    "length": len,
    "coalesce": lambda *a: next((x for x in a if x not in (None, "") and not is_unknown(x)), None),
    "compact": lambda xs: [x for x in xs if x not in (None, "")],
    "trimsuffix": lambda s, x: s[: -len(x)] if x and s.endswith(x) else s,
    "trimprefix": lambda s, x: s[len(x) :] if s.startswith(x) else s,
    "trimspace": lambda s: s.strip(),
    "trim": lambda s, c: s.strip(c),
    "substr": lambda s, o, n: s[o : o + n] if n >= 0 else s[o:],
    "tostring": to_str,
    "tonumber": float,
    "tobool": lambda x: x if isinstance(x, bool) else x == "true",
    "tolist": list,
    "toset": lambda x: list(dict.fromkeys(x)),
    "tomap": dict,
    "keys": lambda m: sorted(m.keys()),
    "values": lambda m: [m[k] for k in sorted(m.keys())],
    "element": lambda xs, i: xs[i % len(xs)],
    "jsonencode": lambda v: json.dumps(v, default=str),
    "jsondecode": json.loads,
    "base64encode": lambda s: s,
    "startswith": lambda s, p: s.startswith(p),
    "endswith": lambda s, p: s.endswith(p),
    "flatten": lambda xs: [y for x in xs for y in (x if isinstance(x, list) else [x])],
    "distinct": lambda xs: list(dict.fromkeys(xs)),
    "max": max,
    "min": min,
    "abs": abs,
    "sort": sorted,
    "zipmap": lambda k, v: dict(zip(k, v, strict=False)),
    "one": lambda xs: xs[0] if xs else None,
    "regex": _regex,
    "formatlist": lambda f, *a: [tf_format(f, *x) for x in zip(*a, strict=False)],
    "sha256": lambda s: "sha256",
    "md5": lambda s: "md5",
    "timestamp": lambda: "timestamp",
    "uuid": lambda: "uuid",
}
