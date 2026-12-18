"""A Terraform root module (one directory) evaluated for one environment.

Ported from the ``apim-map`` tool (``tools/tfmodel.py``): the module is built from the files of
the repository (:class:`FileSet`) instead of a directory on disk; parse errors are collected
instead of printed (docs/ea-map/DESIGN-apim.md §4).
"""

from __future__ import annotations

import posixpath
from typing import Any

import hcl2

from app.services.ea.apim.hcl import (
    Computed,
    Env,
    EvalError,
    FileSet,
    Node,
    Unknown,
    ev,
    is_unknown,
    parse_expr,
)


def _unq(k: Any) -> Any:
    return k[1:-1] if isinstance(k, str) and len(k) >= 2 and k[0] == '"' and k[-1] == '"' else k


def _balanced_whole(s: str) -> bool:
    """True if the ``${`` at 0 closes at the very end."""
    depth = 0
    i = 0
    instr = False
    while i < len(s):
        c = s[i]
        if instr:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                instr = False
        elif c == '"':
            instr = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0 and i != len(s) - 1:
                return False
        i += 1
    return True


def to_ast(v: Any) -> Node:
    """python-hcl2 (v8) gives expression source text; turn it into the evaluator's AST."""
    if isinstance(v, str):
        s = v.strip()
        try:
            if s.startswith("${") and s.endswith("}") and _balanced_whole(s):
                return parse_expr(s[2:-1])
            return parse_expr(s)
        except EvalError:
            return ("lit", v)
    if isinstance(v, bool) or v is None or isinstance(v, int | float):
        return ("lit", v)
    if isinstance(v, list):
        return ("tuple", [to_ast(x) for x in v])
    if isinstance(v, dict):
        return (
            "object",
            [(("lit", _unq(k)), to_ast(x)) for k, x in v.items() if not str(k).startswith("__")],
        )
    return ("lit", v)


class Block:
    def __init__(self, kind: str, type_: str, name: str, body: dict[str, Any], file: str) -> None:
        self.kind = kind  # module | resource | data
        self.type = type_
        self.name = name
        self.body = body
        self.file = file
        self._ast: dict[str, Node | None] = {}

    def ast(self, attr: str) -> Node | None:
        if attr not in self._ast:
            self._ast[attr] = to_ast(self.body[attr]) if attr in self.body else None
        return self._ast[attr]


class TfDir:
    """The ``*.tf`` files of one directory."""

    def __init__(self, path: str, files: FileSet) -> None:
        self.path = path
        self.files = files
        self.variables: dict[str, Any] = {}
        self.locals_src: dict[str, Any] = {}
        self.blocks: dict[tuple[str, str, str], Block] = {}
        self.errors: dict[str, str] = {}
        self.tf_files = sorted(
            p for p in files.files if p.endswith(".tf") and posixpath.dirname(p) == path.rstrip("/")
        )
        for f in self.tf_files:
            try:
                d = hcl2.loads(files.files[f])
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the stack
                self.errors[f] = str(exc)[:300]
                continue
            self._load(d, f)

    def _load(self, d: dict[str, Any], f: str) -> None:
        for vb in d.get("variable", []):
            for k, body in vb.items():
                self.variables[_unq(k)] = body.get("default") if isinstance(body, dict) else None
        for lb in d.get("locals", []):
            for k, v in lb.items():
                if not k.startswith("__"):
                    self.locals_src[k] = v
        for mb in d.get("module", []):
            for k, body in mb.items():
                n = _unq(k)
                self.blocks[("module", "module", n)] = Block("module", "module", n, body, f)
        for rb in d.get("data", []):
            for t, inner in rb.items():
                for k, body in inner.items():
                    n = _unq(k)
                    self.blocks[("data", _unq(t), n)] = Block("data", "data:" + _unq(t), n, body, f)
        for rb in d.get("resource", []):
            for t, inner in rb.items():
                for k, body in inner.items():
                    n = _unq(k)
                    self.blocks[("resource", _unq(t), n)] = Block("resource", _unq(t), n, body, f)

    def text(self) -> str:
        return "".join(self.files.files[f] for f in self.tf_files)

    def env(self, tfvars: list[str]) -> EnvState:
        return EnvState(self, tfvars)


class _Ns:
    def __init__(self, fn: Any) -> None:
        self.fn = fn

    def get_attr(self, name: str) -> Any:
        return self.fn(name)


class Instance:
    """One instance (count/for_each element) of a module or resource."""

    def __init__(self, st: EnvState, block: Block, extra: dict[str, Any]) -> None:
        self.st = st
        self.block = block
        self.extra = extra

    def attr(self, name: str) -> Any:
        a = self.block.ast(name)
        if a is None:
            return Unknown(f"{self.block.name}.{name}")
        return ev(a, self.st.root_env.child(**self.extra))

    def get_attr(self, name: str) -> Any:
        # common computed outputs map to inputs
        alias = {"id": "name", "api_name": "name", "product_id": "product_id"}
        if name in self.block.body:
            return self.attr(name)
        if name in alias and alias[name] in self.block.body:
            return self.attr(alias[name])
        b = self.block
        rtype = b.type
        if b.kind == "module":
            src = str(b.body.get("source", "")).strip('"')
            rtype = "module:" + src.rstrip("/").split("/")[-1].split("?")[0]
        nm = None
        for k in ("name", "storage_account_name"):
            if k in b.body:
                v = self.attr(k)
                if not is_unknown(v):
                    nm = v
                    break
        return Computed(rtype, nm or b.name, name)


class Collection:
    def __init__(self, st: EnvState, block: Block) -> None:
        self.st = st
        self.block = block

    def instances(self) -> list[tuple[Any, Instance]]:
        b = self.block
        env = self.st.root_env
        if "count" in b.body:
            node = b.ast("count")
            n = ev(node, env) if node is not None else 1
            if is_unknown(n):
                n = 1
            try:
                count = int(n)
            except (TypeError, ValueError):
                count = 1
            return [(i, Instance(self.st, b, {"count": {"index": i}})) for i in range(count)]
        if "for_each" in b.body:
            node = b.ast("for_each")
            coll = ev(node, env) if node is not None else Unknown("for_each")
            if is_unknown(coll):
                return []
            if isinstance(coll, list):
                coll = {str(x): x for x in coll}
            if not isinstance(coll, dict):
                return []
            return [
                (k, Instance(self.st, b, {"each": {"key": k, "value": v}})) for k, v in coll.items()
            ]
        return [(None, Instance(self.st, b, {}))]

    def get_index(self, idx: Any) -> Any:
        for k, inst in self.instances():
            if k == idx or str(k) == str(idx):
                return inst
        return Unknown(f"{self.block.name}[{idx}]")

    def get_attr(self, name: str) -> Any:
        b = self.block
        if "count" in b.body or "for_each" in b.body:
            insts = self.instances()
            return insts[0][1].get_attr(name) if insts else Unknown("empty")
        return Instance(self.st, b, {}).get_attr(name)


class EnvState:
    def __init__(self, tfd: TfDir, tfvars: list[str]) -> None:
        self.tfd = tfd
        self.vars: dict[str, Any] = {}
        base_env = Env(lambda n: Unknown(n), tfd.path, tfd.files)
        for k, v in tfd.variables.items():
            try:
                self.vars[k] = ev(to_ast(v), base_env) if v is not None else None
            except Exception:  # noqa: BLE001
                self.vars[k] = Unknown(k)
        for f in tfvars:
            try:
                d = hcl2.loads(tfd.files.files[f])
            except Exception as exc:  # noqa: BLE001
                tfd.errors[f] = str(exc)[:300]
                continue
            for k, v in d.items():
                if k.startswith("__"):
                    continue
                try:
                    self.vars[k] = ev(to_ast(v), base_env)
                except Exception:  # noqa: BLE001
                    self.vars[k] = Unknown(k)
        self.locals: dict[str, Any] = {}
        self._in_progress: set[str] = set()
        self.root_env = Env(self.resolve, tfd.path, tfd.files)

    def local(self, name: str) -> Any:
        if name in self.locals:
            return self.locals[name]
        if name not in self.tfd.locals_src:
            return Unknown(f"local.{name}")
        if name in self._in_progress:
            return Unknown(f"cycle local.{name}")
        self._in_progress.add(name)
        try:
            v = ev(to_ast(self.tfd.locals_src[name]), self.root_env)
        except Exception as e:  # noqa: BLE001
            v = Unknown(f"local.{name}: {e}")
        self._in_progress.discard(name)
        self.locals[name] = v
        return v

    def resolve(self, name: str) -> Any:
        if name == "var":
            return _Ns(lambda n: self.vars.get(n, Unknown(f"var.{n}")))
        if name == "local":
            return _Ns(self.local)
        if name == "module":
            return _Ns(lambda n: self.collection("module", "module", n))
        if name == "path":
            return {"module": ".", "root": "."}
        if name == "terraform":
            return {"workspace": "default"}
        if name == "data":
            return _Ns(lambda t: _Ns(lambda n: self.collection("data", t, n)))
        if name.startswith(("azurerm_", "azuread_", "random_")):
            return _Ns(lambda n: self.collection("resource", name, n))
        return Unknown(name)

    def collection(self, kind: str, type_: str, name: str) -> Any:
        b = self.tfd.blocks.get((kind, type_, name))
        if b is None:
            return Unknown(f"{type_}.{name}")
        return Collection(self, b)
