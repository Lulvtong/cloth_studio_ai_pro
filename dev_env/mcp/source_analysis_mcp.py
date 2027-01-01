"""Source Analysis MCP for Cloth Studio AI Pro.

Read-only project structure, symbol, reference, dependency and change-scope analysis.
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import MCPServer, ROOT, find_git, git_info, rel_path, safe_project_path  # noqa: E402

mcp = MCPServer("cloth-source-analysis", "1.0.0")

PY_EXTS = {".py"}
CPP_EXTS = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".cu"}
CODE_EXTS = PY_EXTS | CPP_EXTS
SKIP_PARTS = {".git", ".venv", "dist", "__pycache__", ".pytest_cache", "node_modules", "logs", "reports", "build", "CMakeFiles", "_deps"}
CONTROL_WORDS = {"if", "for", "while", "switch", "catch", "return", "else", "do", "sizeof", "alignof"}


def _skip(rel: Path) -> bool:
    parts = rel.parts
    if any(p in SKIP_PARTS or p.startswith("build-") for p in parts):
        return True
    if "docs" in parts and any(p in ("evidence", "screenshots") for p in parts):
        return True
    return False


def iter_files(exts: Optional[set] = None) -> List[Path]:
    files: List[Path] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if _skip(rel):
            continue
        if exts is not None and p.suffix.lower() not in exts:
            continue
        files.append(p)
    return sorted(files)


def _strip_cpp_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def outline_python(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(text)
    imports: List[str] = []
    symbols: List[Dict[str, Any]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level + (node.module or "")
            imports.append(prefix)

    def sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        try:
            return f"{node.name}({ast.unparse(node.args)})"
        except Exception:  # noqa: BLE001
            return f"{node.name}(...)"

    def walk(body: Iterable[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qual = f"{prefix}{node.name}"
                symbols.append(
                    {
                        "name": node.name,
                        "qualname": qual,
                        "kind": "class",
                        "line": node.lineno,
                        "end_line": getattr(node, "end_lineno", node.lineno),
                        "signature": ", ".join(ast.unparse(b) for b in node.bases),
                    }
                )
                walk(node.body, prefix=qual + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}{node.name}"
                symbols.append(
                    {
                        "name": node.name,
                        "qualname": qual,
                        "kind": "function" if not prefix else "method",
                        "line": node.lineno,
                        "end_line": getattr(node, "end_lineno", node.lineno),
                        "signature": sig(node),
                    }
                )

    walk(tree.body)
    return {
        "file": rel_path(path),
        "language": "python",
        "lines": text.count("\n") + 1,
        "imports": sorted(set(x for x in imports if x)),
        "symbols": symbols,
    }


def outline_cpp(path: Path) -> Dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    text = _strip_cpp_comments(raw)
    includes = re.findall(r'^\s*#include\s*[<"]([^>"]+)[>"]', text, flags=re.M)
    symbols: List[Dict[str, Any]] = []
    for m in re.finditer(r"^\s*(class|struct)\s+([A-Za-z_]\w*)", text, flags=re.M):
        symbols.append(
            {
                "name": m.group(2),
                "qualname": m.group(2),
                "kind": m.group(1),
                "line": text[: m.start()].count("\n") + 1,
                "signature": m.group(0).strip(),
            }
        )
    fn_re = re.compile(
        r"(?m)^[ \t]*(?:template\s*<[^>\n]*>\s*)?"
        r"(?:[A-Za-z_~][\w:<>,~*& \t]*?)[ \t]+"
        r"((?:[A-Za-z_]\w*::)*[A-Za-z_]\w*)\s*"
        r"\(([^;{}]{0,350})\)\s*(?:const\s*)?(?:noexcept[^{;]*)?\s*\{"
    )
    seen: set = set()
    for m in fn_re.finditer(text):
        qual = m.group(1)
        short = qual.split("::")[-1]
        if short in CONTROL_WORDS:
            continue
        line = text[: m.start()].count("\n") + 1
        key = (qual, line)
        if key in seen:
            continue
        seen.add(key)
        symbols.append(
            {
                "name": short,
                "qualname": qual,
                "kind": "constructor" if qual.split("::")[-2:-1] == [short] else "function",
                "line": line,
                "signature": f"{qual}({m.group(2).strip()[:220]})",
            }
        )
    return {
        "file": rel_path(path),
        "language": "cpp",
        "lines": raw.count("\n") + 1,
        "imports": sorted(set(includes)),
        "symbols": symbols,
    }


def outline_file_data(path: Path) -> Dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix in PY_EXTS:
        return outline_python(path)
    if suffix in CPP_EXTS:
        return outline_cpp(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    return {"file": rel_path(path), "language": "text", "lines": text.count("\n") + 1, "imports": [], "symbols": []}


def all_outlines() -> List[Dict[str, Any]]:
    return [outline_file_data(p) for p in iter_files(CODE_EXTS)]


def _resolve_cpp_include(src: Path, inc: str) -> Optional[Path]:
    candidates = [src.parent / inc]
    for inc_dir in (ROOT / "engine").rglob("include"):
        if inc_dir.is_dir():
            candidates.append(inc_dir / inc)
    candidates.append(ROOT / inc)
    for cand in candidates:
        try:
            if cand.is_file() and cand.resolve().is_relative_to(ROOT):
                return cand.resolve()
        except (OSError, ValueError):
            continue
    return None


def _python_import_targets(path: Path, tree: ast.AST) -> List[Path]:
    targets: List[Path] = []

    def mod_to_path(base: Path, module: str) -> Optional[Path]:
        mod_path = base.joinpath(*module.split(".")) if module else base
        for cand in (mod_path.with_suffix(".py"), mod_path / "__init__.py"):
            if cand.is_file() and cand.resolve().is_relative_to(ROOT):
                return cand.resolve()
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = path.parent if (node.level or 0) > 0 else ROOT / "blender_addon"
            if (node.level or 0) > 1:
                base = path.parents[(node.level or 1) - 1]
            target = mod_to_path(base, node.module or "")
            if target:
                targets.append(target)
            for alias in node.names:
                sub = mod_to_path(base, f"{node.module or ''}.{alias.name}".strip("."))
                if sub:
                    targets.append(sub)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                for base in (path.parent, ROOT, ROOT / "blender_addon"):
                    target = mod_to_path(base, alias.name)
                    if target:
                        targets.append(target)
                        break
    return targets


def dependency_edges() -> Dict[str, List[Dict[str, str]]]:
    edges: Dict[str, List[Dict[str, str]]] = {}
    for p in iter_files(CODE_EXTS):
        src = rel_path(p)
        edges[src] = []
        try:
            if p.suffix.lower() in PY_EXTS:
                tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
                for t in _python_import_targets(p, tree):
                    edges[src].append({"target": rel_path(t), "kind": "python-import"})
            else:
                raw = p.read_text(encoding="utf-8", errors="replace")
                for inc in re.findall(r'^\s*#include\s*"([^"]+)"', raw, flags=re.M):
                    t = _resolve_cpp_include(p, inc)
                    if t:
                        edges[src].append({"target": rel_path(t), "kind": "cpp-include"})
        except (SyntaxError, OSError, ValueError):
            pass
    return edges


@mcp.tool("project_overview", "项目总览：文件统计、目录结构、脚本/测试/构建入口与当前 Git 分支。")
def project_overview() -> Dict[str, Any]:
    files = iter_files()
    by_ext: Dict[str, int] = {}
    for p in files:
        ext = p.suffix.lower() or "<none>"
        by_ext[ext] = by_ext.get(ext, 0) + 1
    tests = [rel_path(p) for p in files if p.parent.name == "tests"]
    scripts = [rel_path(p) for p in files if "scripts" in p.parts]
    tools = [rel_path(p) for p in files if "tools" in p.parts]
    return {
        "project_root": str(ROOT),
        "git": git_info(),
        "file_count": len(files),
        "files_by_extension": dict(sorted(by_ext.items(), key=lambda kv: -kv[1])),
        "top_level": sorted(p.name for p in ROOT.iterdir() if not p.name.startswith(".git")),
        "tests": tests[:80],
        "scripts": scripts[:40],
        "tools_count": len(tools),
        "build_entrypoints": {
            "engine": "engine/CMakeLists.txt",
            "windows": "scripts/build_windows.ps1",
            "linux": "scripts/build_linux.sh",
            "blender_manifest": "blender_addon/blender_manifest.toml",
        },
        "mcp_servers": [rel_path(p) for p in sorted((ROOT / "dev_env" / "mcp").glob("*_mcp.py"))],
    }


@mcp.tool(
    "list_symbols",
    "列出 Python/C++ 类与函数符号；可用 path 限定子目录或文件。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "可选，项目内相对路径过滤"},
            "kind": {"type": "string", "description": "可选：class/struct/function/method"},
            "limit": {"type": "integer", "default": 400},
        },
    },
)
def list_symbols(path: str = "", kind: str = "", limit: int = 400) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 2000))
    filter_path = rel_path(safe_project_path(path)) if path else ""
    items: List[Dict[str, Any]] = []
    for data in all_outlines():
        if filter_path and not data["file"].startswith(filter_path):
            continue
        for s in data["symbols"]:
            if kind and s["kind"] != kind:
                continue
            items.append({**s, "file": data["file"]})
            if len(items) >= limit:
                return {"count": len(items), "truncated": True, "symbols": items}
    return {"count": len(items), "truncated": False, "symbols": items}


@mcp.tool(
    "find_symbol",
    "按名称查找符号定义位置（支持子串、大小写不敏感）。",
    {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 100}}, "required": ["query"]},
)
def find_symbol(query: str, limit: int = 100) -> Dict[str, Any]:
    q = query.lower()
    limit = max(1, min(int(limit), 500))
    hits: List[Dict[str, Any]] = []
    for data in all_outlines():
        for s in data["symbols"]:
            if q in s["name"].lower() or q in s.get("qualname", "").lower():
                hits.append({**s, "file": data["file"]})
                if len(hits) >= limit:
                    return {"query": query, "count": len(hits), "truncated": True, "hits": hits}
    return {"query": query, "count": len(hits), "truncated": False, "hits": hits}


@mcp.tool(
    "find_references",
    "按精确单词查找代码引用位置，返回上下文行。",
    {"type": "object", "properties": {"symbol": {"type": "string"}, "limit": {"type": "integer", "default": 120}}, "required": ["symbol"]},
)
def find_references(symbol: str, limit: int = 120) -> Dict[str, Any]:
    if not re.match(r"^[A-Za-z_]\w*(::[A-Za-z_]\w*)?$", symbol):
        raise ValueError("symbol 必须是合法标识符（可含 ::）")
    limit = max(1, min(int(limit), 800))
    word = symbol.split("::")[-1]
    rx = re.compile(rf"\b{re.escape(word)}\b")
    refs: List[Dict[str, Any]] = []
    for p in iter_files(CODE_EXTS):
        text = p.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for i, line in enumerate(lines, 1):
            if rx.search(line):
                refs.append({"file": rel_path(p), "line": i, "text": line.strip()[:240]})
                if len(refs) >= limit:
                    return {"symbol": symbol, "count": len(refs), "truncated": True, "references": refs}
    return {"symbol": symbol, "count": len(refs), "truncated": False, "references": refs}


@mcp.tool(
    "dependency_graph",
    "分析 C++ #include 与 Python import 的本地依赖边；可用 path 过滤节点。",
    {"type": "object", "properties": {"path": {"type": "string", "default": ""}, "limit": {"type": "integer", "default": 1200}}},
)
def dependency_graph(path: str = "", limit: int = 1200) -> Dict[str, Any]:
    edges = dependency_edges()
    needle = rel_path(safe_project_path(path)) if path else ""
    flat: List[Dict[str, str]] = []
    for src, outs in edges.items():
        for e in outs:
            if needle and needle not in src and needle not in e["target"]:
                continue
            flat.append({"source": src, "target": e["target"], "kind": e["kind"]})
            if len(flat) >= limit:
                return {"nodes": len(edges), "edges": len(flat), "truncated": True, "edge_list": flat}
    incoming: Dict[str, int] = {}
    for e in flat:
        incoming[e["target"]] = incoming.get(e["target"], 0) + 1
    return {
        "nodes": len(edges),
        "edges": len(flat),
        "truncated": False,
        "most_included": sorted(incoming.items(), key=lambda kv: -kv[1])[:15],
        "edge_list": flat,
    }


@mcp.tool(
    "outline_file",
    "输出单个 Python/C++ 文件的导入与符号结构。",
    {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
)
def outline_file(path: str) -> Dict[str, Any]:
    p = safe_project_path(path, must_exist=True)
    if p.is_dir():
        raise ValueError("path 需要指向文件")
    return outline_file_data(p)


@mcp.tool(
    "changed_scope",
    "基于 Git 分支差异计算修改范围、相关测试和反向依赖（默认对比 main）。",
    {"type": "object", "properties": {"base": {"type": "string", "default": "main"}}},
)
def changed_scope(base: str = "main") -> Dict[str, Any]:
    git = find_git()
    if not git:
        raise RuntimeError("未找到 git，无法计算变更范围")
    if not re.match(r"^[A-Za-z0-9_./-]+$", base):
        raise ValueError("base 参数包含非法字符")
    diff = subprocess.run(
        [git, "diff", "--name-status", base], cwd=str(ROOT), capture_output=True, text=True, errors="replace"
    )
    if diff.returncode != 0:
        raise RuntimeError(f"git diff 失败: {diff.stderr.strip()}")
    changed: List[Dict[str, str]] = []
    for line in diff.stdout.splitlines():
        toks = line.split("\t")
        if len(toks) >= 2:
            status = toks[0]
            path = toks[-1]
            if status.startswith("R") and len(toks) >= 3:
                path = toks[2]
            changed.append({"status": status, "file": path})
    status = subprocess.run([git, "status", "--porcelain"], cwd=str(ROOT), capture_output=True, text=True)
    for line in status.stdout.splitlines():
        if line.startswith("?? "):
            changed.append({"status": "?", "file": line[3:].strip()})
    files = sorted({c["file"] for c in changed})
    tests = [rel_path(p) for p in iter_files(PY_EXTS) if p.parent.name == "tests"]
    related_tests: List[str] = []
    for f in files:
        stem = Path(f).stem
        if len(stem) < 3:
            continue
        for t in tests:
            if stem in t or stem in (ROOT / t).read_text(encoding="utf-8", errors="ignore"):
                if t not in related_tests:
                    related_tests.append(t)
    edges = dependency_edges()
    impacted: List[str] = []
    for src, outs in edges.items():
        if any(e["target"] in files for e in outs):
            impacted.append(src)
    return {
        "base": base,
        "base_ref": git_info(),
        "changed_count": len(files),
        "changed_files": changed,
        "related_tests": related_tests[:60],
        "reverse_dependencies": sorted(impacted)[:80],
        "note": "只读分析；不会修改或提交任何文件。",
    }


if __name__ == "__main__":
    mcp.serve()
