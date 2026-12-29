"""Synthetic benchmark comparing legacy per-line blame vs commit-pinned batch blame and summary mode.

Run from the repository root:
    python benchmarks/blame_benchmark.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pr_diff_notifier.core.attribution import BlameCache  # noqa: E402
from pr_diff_notifier.core.config import ScanConfig  # noqa: E402
from pr_diff_notifier.core.git_client import GitClient  # noqa: E402
from pr_diff_notifier.core.models import PullRequestMetadata  # noqa: E402
from pr_diff_notifier.core.service import scan_pull_request  # noqa: E402


def _run_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _create_synthetic_repo(repo_path: Path, num_files: int, lines_per_file: int) -> str:
    _run_git(repo_path, "init", "-b", "development")
    _run_git(repo_path, "config", "user.name", "Base Author")
    _run_git(repo_path, "config", "user.email", "base@example.com")

    for idx in range(num_files):
        content = "".join(f"key_{n} = {n}\n" for n in range(lines_per_file))
        (repo_path / f"module_{idx}.toml").write_text(content, encoding="utf-8")

    _run_git(repo_path, "add", "-A")
    _run_git(repo_path, "commit", "-m", "initial config files")
    _run_git(repo_path, "remote", "add", "origin", str(repo_path))
    _run_git(repo_path, "fetch", "origin")

    _run_git(repo_path, "checkout", "-b", "feature/benchmark")
    _run_git(repo_path, "config", "user.name", "Feature Author")
    _run_git(repo_path, "config", "user.email", "feature@example.com")

    for idx in range(num_files):
        content = "".join(f"key_{n} = {n + 1000}\n" for n in range(lines_per_file))
        (repo_path / f"module_{idx}.toml").write_text(content, encoding="utf-8")

    _run_git(repo_path, "add", "-A")
    _run_git(repo_path, "commit", "-m", "modify all config lines")
    _run_git(repo_path, "fetch", "origin")
    return _run_git(repo_path, "rev-parse", "HEAD")


class CountingGitClient(GitClient):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.commands: list[list[str]] = []

    def _run(self, args, *pargs, **kwargs):
        self.commands.append(list(args))
        return super()._run(args, *pargs, **kwargs)


def run_benchmark(num_files: int = 5, lines_per_file: int = 30) -> dict[str, dict[str, float | int]]:
    with tempfile.TemporaryDirectory() as tmp:
        repo_path = Path(tmp) / "repo"
        repo_path.mkdir()
        head_sha = _create_synthetic_repo(repo_path, num_files, lines_per_file)

        metadata = PullRequestMetadata(
            title="Synthetic benchmark PR",
            base_branch="development",
            source_branch="feature/benchmark",
        )

        # 1. Legacy per-line blame baseline (1 git blame -L call per changed line)
        legacy_client = CountingGitClient(cwd=repo_path)
        legacy_config = ScanConfig(
            repository_path=str(repo_path),
            commit_hash=head_sha,
            base_branch="development",
            source_branch="feature/benchmark",
            extensions=("toml",),
            detail_enabled=True,
        )
        t0 = time.perf_counter()
        legacy_outcome = scan_pull_request(
            legacy_config,
            metadata,
            client=legacy_client,
            author_lookup=lambda path, line: legacy_client.blame_author(path, line),
        )
        legacy_ms = (time.perf_counter() - t0) * 1000.0
        legacy_blame = sum(1 for c in legacy_client.commands if c and c[0] == "blame")

        # 2. Issue #008 optimized commit-pinned batch blame + scan cache (detailed mode)
        batch_client = CountingGitClient(cwd=repo_path)
        batch_cache = BlameCache()
        batch_config = ScanConfig(
            repository_path=str(repo_path),
            commit_hash=head_sha,
            base_branch="development",
            source_branch="feature/benchmark",
            extensions=("toml",),
            detail_enabled=True,
        )
        t1 = time.perf_counter()
        batch_outcome = scan_pull_request(
            batch_config,
            metadata,
            client=batch_client,
            blame_cache=batch_cache,
        )
        batch_ms = (time.perf_counter() - t1) * 1000.0
        batch_blame = sum(1 for c in batch_client.commands if c and c[0] == "blame")

        # 3. Issue #008 default summary-only mode (zero blame, zero commit log)
        summary_client = CountingGitClient(cwd=repo_path)
        summary_config = ScanConfig(
            repository_path=str(repo_path),
            commit_hash=head_sha,
            base_branch="development",
            source_branch="feature/benchmark",
            extensions=("toml",),
            detail_enabled=False,
        )
        t2 = time.perf_counter()
        scan_pull_request(
            summary_config,
            metadata,
            client=summary_client,
        )
        summary_ms = (time.perf_counter() - t2) * 1000.0
        summary_blame = sum(1 for c in summary_client.commands if c and c[0] == "blame")

        changed_lines = sum(len(f.lines) for f in (batch_outcome.report.files if batch_outcome.report else ()))
        assert legacy_outcome.report is not None and batch_outcome.report is not None

        return {
            "workload": {
                "files": num_files,
                "lines_per_file": lines_per_file,
                "changed_lines": changed_lines,
            },
            "legacy_per_line": {
                "total_subprocesses": len(legacy_client.commands),
                "blame_subprocesses": legacy_blame,
                "runtime_ms": round(legacy_ms, 2),
            },
            "batch_blame_detailed": {
                "total_subprocesses": len(batch_client.commands),
                "blame_subprocesses": batch_blame,
                "cache_hits": batch_cache.cache_hits,
                "cache_misses": batch_cache.cache_misses,
                "runtime_ms": round(batch_ms, 2),
            },
            "summary_default": {
                "total_subprocesses": len(summary_client.commands),
                "blame_subprocesses": summary_blame,
                "runtime_ms": round(summary_ms, 2),
            },
        }


def main() -> None:
    results = run_benchmark()
    w = results["workload"]
    print(
        f"Workload: {w['files']} files x {w['lines_per_file']} modified lines "
        f"({w['changed_lines']} diff lines: deleted + added)"
    )
    print(f"{'Mode':<26} {'Total Git Calls':>16} {'Blame Calls':>12} {'Runtime (ms)':>14}")
    print("-" * 72)
    for key, label in (
        ("legacy_per_line", "Legacy per-line blame"),
        ("batch_blame_detailed", "Batch blame + cache"),
        ("summary_default", "Summary mode (default)"),
    ):
        row = results[key]
        print(
            f"{label:<26} {row['total_subprocesses']:>16} "
            f"{row['blame_subprocesses']:>12} {row['runtime_ms']:>14.2f}"
        )


if __name__ == "__main__":
    main()
