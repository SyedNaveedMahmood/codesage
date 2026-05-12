import ast
import fnmatch
import re
import subprocess
from pathlib import Path


SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "env"}


def _safe_resolve(repo_path: Path, path: str = "") -> Path:
    repo_root = repo_path.resolve()
    target = (repo_root / path).resolve()
    if target != repo_root and not target.is_relative_to(repo_root):
        raise ValueError("Path not allowed")
    return target


def _relative(repo_path: Path, path: Path) -> str:
    return path.relative_to(repo_path.resolve()).as_posix()


def list_files(repo_path: Path, path: str, pattern: str = None) -> dict:
    """Return files and directories directly inside a repository directory."""
    target = _safe_resolve(repo_path, path)
    if not target.exists():
        return {"files": [], "directories": [], "total_count": 0, "error": "Path not found"}
    if not target.is_dir():
        return {"files": [], "directories": [], "total_count": 0, "error": "Path is not a directory"}

    files = []
    directories = []
    for child in sorted(target.iterdir(), key=lambda item: item.name):
        if child.name.startswith(".") and child.name != ".github":
            continue
        if child.is_dir():
            if child.name in SKIP_DIRS:
                continue
            directories.append(_relative(repo_path, child))
        elif child.is_file() and (not pattern or fnmatch.fnmatch(child.name, pattern)):
            files.append(_relative(repo_path, child))

    return {
        "files": files,
        "directories": directories,
        "total_count": len(files) + len(directories),
    }


def read_file(repo_path: Path, path: str, start_line: int = 1, end_line: int = 300) -> dict:
    """Read a safe line range from a repository file."""
    target = _safe_resolve(repo_path, path)
    if not target.exists():
        return {"error": "File not found"}
    if not target.is_file():
        return {"error": "Path is not a file"}

    start_line = max(int(start_line or 1), 1)
    end_line = max(int(end_line or 300), start_line)

    with target.open("r", encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()

    total_lines = len(lines)
    selected = lines[start_line - 1 : end_line]
    actual_end = min(end_line, total_lines)
    has_more = actual_end < total_lines

    return {
        "content": "".join(selected),
        "start_line": start_line,
        "end_line": actual_end,
        "has_more": has_more,
        "next_start": actual_end + 1 if has_more else None,
        "total_lines": total_lines,
    }


def search_code(repo_path: Path, query: str, file_pattern: str = "*.py") -> dict:
    """Search code with grep and return up to 50 matches with nearby context."""
    repo_root = repo_path.resolve()
    command = [
        "grep",
        "-rn",
        "--include",
        file_pattern,
        "-B",
        "2",
        "-A",
        "2",
        query,
        str(repo_root),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"matches": [], "total": 0, "error": "Search timed out"}

    if result.returncode not in (0, 1):
        return {"matches": [], "total": 0, "error": result.stderr.strip()}

    matches = []
    context_before = []
    current_match = None
    for raw_line in result.stdout.splitlines():
        if raw_line == "--":
            if current_match:
                matches.append(current_match)
                current_match = None
            context_before = []
            continue

        parsed = _parse_grep_line(raw_line, repo_root)
        if not parsed:
            continue
        file_path, line_number, content, is_match = parsed

        if is_match:
            if current_match:
                matches.append(current_match)
            current_match = {
                "file": file_path,
                "line": line_number,
                "content": content,
                "context_before": "\n".join(context_before[-2:]),
                "context_after": "",
            }
            context_before = []
        elif current_match:
            after = current_match["context_after"]
            current_match["context_after"] = f"{after}\n{content}".strip()
        else:
            context_before.append(content)

        if len(matches) >= 50:
            break

    if current_match and len(matches) < 50:
        matches.append(current_match)

    return {"matches": matches[:50], "total": len(matches)}


def _parse_grep_line(line: str, repo_root: Path):
    match = re.match(r"^(.*?)([-:])(\d+)\2(.*)$", line)
    if not match:
        return None
    absolute_file, separator, line_number, content = match.groups()
    try:
        relative_file = Path(absolute_file).resolve().relative_to(repo_root).as_posix()
    except ValueError:
        relative_file = absolute_file
    return relative_file, int(line_number), content, separator == ":"


def get_file_summary(repo_path: Path, path: str) -> dict:
    """Return an AST-based structural summary for a Python file."""
    target = _safe_resolve(repo_path, path)
    if not target.exists():
        return {"error": "File not found"}
    if not target.is_file():
        return {"error": "Path is not a file"}

    content = target.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        return _regex_summary(content, parse_error=str(exc))

    classes = []
    functions = []
    imports = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes.append(
                {
                    "name": node.name,
                    "line": node.lineno,
                    "methods": [
                        item.name
                        for item in node.body
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    ],
                }
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append({"name": node.name, "line": node.lineno})
        elif isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            imports.append(f"from {module} import {', '.join(alias.name for alias in node.names)}")

    docstring = ast.get_docstring(tree) or ""
    return {
        "classes": classes,
        "functions": functions,
        "imports": imports,
        "docstring": docstring[:200],
    }


def _regex_summary(content: str, parse_error: str) -> dict:
    classes = []
    functions = []
    imports = []
    for index, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        class_match = re.match(r"class\s+([A-Za-z_][A-Za-z0-9_]*)", stripped)
        func_match = re.match(r"(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", stripped)
        if class_match:
            classes.append({"name": class_match.group(1), "line": index, "methods": []})
        elif func_match:
            functions.append({"name": func_match.group(1), "line": index})
        elif stripped.startswith(("import ", "from ")):
            imports.append(stripped)
    return {
        "classes": classes,
        "functions": functions,
        "imports": imports,
        "docstring": "",
        "parse_error": parse_error,
    }


def get_repo_structure(repo_path: Path) -> dict:
    """Walk two levels deep and return a formatted tree string."""
    repo_root = repo_path.resolve()
    lines = [repo_root.name + "/"]
    _append_tree_lines(repo_root, repo_root, lines, depth=0, max_depth=2)
    return {"structure": "\n".join(lines)}


def _append_tree_lines(repo_root: Path, current: Path, lines: list[str], depth: int, max_depth: int) -> None:
    if depth >= max_depth:
        return

    children = []
    for child in sorted(current.iterdir(), key=lambda item: (not item.is_dir(), item.name)):
        if child.name in SKIP_DIRS:
            continue
        if child.name.startswith(".") and child.name != ".github":
            continue
        children.append(child)

    for child in children:
        prefix = "  " * (depth + 1)
        if child.is_dir():
            lines.append(f"{prefix}{child.name}/")
            _append_tree_lines(repo_root, child, lines, depth + 1, max_depth)
        else:
            lines.append(f"{prefix}{child.name}")
