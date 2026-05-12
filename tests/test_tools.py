from pathlib import Path

import pytest

from agent.tools.code_tools import (
    get_file_summary,
    get_repo_structure,
    list_files,
    read_file,
    search_code,
)


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    package = repo / "package"
    package.mkdir(parents=True)
    (repo / "README.md").write_text("# Sample\n", encoding="utf-8")
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "module.py").write_text(
        '"""Module docs."""\n'
        "import os\n"
        "from pathlib import Path\n\n"
        "class Service:\n"
        "    def run(self):\n"
        "        return helper()\n\n"
        "def helper():\n"
        "    return 'needle'\n",
        encoding="utf-8",
    )
    (package / "large.py").write_text(
        "\n".join(f"line {index}" for index in range(1, 351)),
        encoding="utf-8",
    )
    return repo


def test_list_files(sample_repo):
    result = list_files(sample_repo, "package", "*.py")

    assert result["total_count"] == 3
    assert "package/module.py" in result["files"]
    assert "package/large.py" in result["files"]
    assert "package/__init__.py" in result["files"]


def test_read_file_chunks_large_file(sample_repo):
    result = read_file(sample_repo, "package/large.py", start_line=1, end_line=300)

    assert result["start_line"] == 1
    assert result["end_line"] == 300
    assert result["has_more"] is True
    assert result["next_start"] == 301
    assert result["total_lines"] == 350


def test_read_file_blocks_path_traversal(sample_repo):
    with pytest.raises(ValueError, match="Path not allowed"):
        read_file(sample_repo, "../outside.py")


def test_search_code(sample_repo):
    result = search_code(sample_repo, "helper", "*.py")

    assert result["total"] >= 1
    assert any(match["file"] == "package/module.py" for match in result["matches"])
    assert any("helper" in match["content"] for match in result["matches"])


def test_get_file_summary(sample_repo):
    result = get_file_summary(sample_repo, "package/module.py")

    assert result["docstring"] == "Module docs."
    assert result["classes"][0]["name"] == "Service"
    assert result["classes"][0]["methods"] == ["run"]
    assert {"name": "helper", "line": 9} in result["functions"]
    assert "os" in result["imports"]


def test_get_repo_structure(sample_repo):
    result = get_repo_structure(sample_repo)

    assert "sample_repo/" in result["structure"]
    assert "package/" in result["structure"]
    assert "module.py" in result["structure"]
