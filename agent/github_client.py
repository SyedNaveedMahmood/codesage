import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "codesage.settings")

from django.conf import settings
import github


class GitHubClient:
    def __init__(self):
        self.clone_dir = Path(settings.REPO_CLONE_DIR)
        self.clone_dir.mkdir(parents=True, exist_ok=True)
        token = settings.GITHUB_TOKEN
        self.gh = github.Github(token) if token else github.Github()

    def parse_repo_url(self, url: str) -> tuple[str, str]:
        """Extract (owner, name) from a GitHub URL."""
        normalized = url.rstrip("/").removesuffix(".git")
        parts = normalized.split("github.com/")[-1].split("/")
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise ValueError("Invalid GitHub repository URL")
        return parts[0], parts[1]

    def normalize_repo_url(self, url: str) -> str:
        return url.rstrip("/").removesuffix(".git")

    def get_repo_metadata(self, repo_url: str) -> dict:
        """Fetch repo info from GitHub API."""
        owner, name = self.parse_repo_url(repo_url)
        repo = self.gh.get_repo(f"{owner}/{name}")
        languages = repo.get_languages()
        numeric_languages = {}
        for language, count in languages.items():
            try:
                numeric_languages[language] = int(count)
            except (TypeError, ValueError):
                continue

        total = sum(numeric_languages.values()) or 1
        return {
            "name": repo.name,
            "owner": owner,
            "default_branch": repo.default_branch,
            "primary_language": repo.language or "",
            "language_breakdown": {
                k: round(v / total * 100, 1) for k, v in numeric_languages.items()
            },
            "stars": int(repo.stargazers_count or 0),
            "description": repo.description or "",
        }

    def clone_or_refresh(self, repo_url: str) -> Path:
        """
        Clone to /tmp/codesage_repos/{owner}_{name}/.
        Reuse if < 24h old. Pull if older.
        """
        owner, name = self.parse_repo_url(repo_url)
        dest = self.clone_dir / f"{owner}_{name}"

        if dest.exists():
            mtime = datetime.fromtimestamp(dest.stat().st_mtime)
            if datetime.now() - mtime < timedelta(hours=24):
                return dest
            subprocess.run(
                ["git", "-C", str(dest), "pull", "--quiet"],
                timeout=60,
                check=False,
            )
            return dest

        subprocess.run(
            ["git", "clone", "--depth=1", "--quiet", repo_url, str(dest)],
            timeout=120,
            check=True,
        )
        return dest
