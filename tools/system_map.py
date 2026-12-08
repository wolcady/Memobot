"""MQTP AUD-001: Memobot sistem haritası üretici (salt okunur, statik analiz).

Kaynak kodu AST ile tarar; modül / paket bağımlılık grafiğini, dış kütüphaneleri, giriş noktalarını
ve satır sayılarını çıkarır. Kod çalıştırmaz, import etmez.

Kullanım:  python tools/system_map.py [--root .] [--out MQTP_SYSTEM_MAP.json]
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

VERSION = "1.0.0"
SKIP_DIRS = {"tests", ".git", ".github", "__pycache__", "data", "ui", "schema", "cloud",
             "Claude outputs", "OLCEK_YUK_OLCUMLERI", ".claude", "venv", ".venv"}


def _py_files(root: Path):
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        yield rel


def _mod_name(rel: Path) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_from(mod: str, is_pkg: bool, level: int, name: str | None) -> str:
    base = mod.split(".") if is_pkg else mod.split(".")[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join([*base, name] if name else base)


def scan(root: Path) -> dict:
    root = root.resolve()
    files = list(_py_files(root))
    modules = {_mod_name(r): r for r in files}
    tops = {m.split(".")[0] for m in modules}
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    mods_out: dict[str, dict] = {}
    for mod, rel in modules.items():
        src = (root / rel).read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src)
        except SyntaxError as exc:  # pragma: no cover - gerçek dosyada olmamalı
            mods_out[mod] = {"path": rel.as_posix(), "error": f"SyntaxError: {exc}"}
            continue
        internal, external = set(), set()
        lazy = set()
        is_pkg = rel.name == "__init__.py"
        top_level_nodes = set(id(n) for n in tree.body)
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    targets = [_resolve_from(mod, is_pkg, node.level, node.module)]
                elif node.module:
                    targets = [node.module]
            for t in targets:
                top = t.split(".")[0]
                if top in tops:
                    internal.add(t)
                    if id(node) not in top_level_nodes:
                        lazy.add(t)
                elif top and top not in stdlib and top != "__future__":
                    external.add(top)
        main = any(isinstance(n, ast.If) and "__main__" in ast.unparse(n.test) for n in tree.body)
        classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
        mods_out[mod] = {
            "path": rel.as_posix(),
            "loc": src.count("\n") + 1,
            "imports_internal": sorted(internal),
            "imports_internal_lazy": sorted(lazy),
            "imports_external": sorted(external),
            "entry_point": main,
            "classes": classes,
        }
    # paket düzeyi grafik
    pkg_edges: dict[str, set] = {}
    eager_edges: dict[str, set] = {}
    pkg_stats: dict[str, dict] = {}
    for mod, info in mods_out.items():
        pkg = mod.split(".")[0]
        st = pkg_stats.setdefault(pkg, {"modules": 0, "loc": 0, "external": set(), "entry_points": []})
        st["modules"] += 1
        st["loc"] += info.get("loc", 0)
        st["external"].update(info.get("imports_external", []))
        if info.get("entry_point"):
            st["entry_points"].append(mod)
        for t in info.get("imports_internal", []):
            tp = t.split(".")[0]
            if tp != pkg:
                pkg_edges.setdefault(pkg, set()).add(tp)
                if t not in info.get("imports_internal_lazy", []):
                    eager_edges.setdefault(pkg, set()).add(tp)
    rev: dict[str, set] = {}
    for a, bs in pkg_edges.items():
        for b in bs:
            rev.setdefault(b, set()).add(a)
    def _cycles(edges):
        return [list(c) for c in sorted({tuple(sorted((a, b))) for a, bs in edges.items() for b in bs
                                         if a in edges.get(b, set())})]
    packages = {
        p: {"modules": s["modules"], "loc": s["loc"], "external": sorted(s["external"]),
            "entry_points": sorted(s["entry_points"]),
            "depends_on": sorted(pkg_edges.get(p, ())),
            "depends_on_eager": sorted(eager_edges.get(p, ())), "used_by": sorted(rev.get(p, ()))}
        for p, s in sorted(pkg_stats.items())
    }
    ext_all = sorted({e for s in pkg_stats.values() for e in s["external"]})
    return {
        "generator": f"tools/system_map.py {VERSION}",
        "scope": "tests/ hariç tüm .py (statik AST, kod çalıştırılmadı)",
        "totals": {"modules": len(mods_out), "loc": sum(m.get("loc", 0) for m in mods_out.values()),
                   "packages": len(packages)},
        "external_libraries": ext_all,
        "package_cycles": _cycles(pkg_edges),
        "package_cycles_eager": _cycles(eager_edges),
        "packages": packages,
        "modules": dict(sorted(mods_out.items())),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--out", default="MQTP_SYSTEM_MAP.json")
    a = ap.parse_args(argv)
    data = scan(Path(a.root))
    Path(a.out).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    t = data["totals"]
    print(f"{t['packages']} paket, {t['modules']} modül, {t['loc']} satır -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
