from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path

from pr_diff_notifier.core.errors import GitError

DEFAULT_TIMEOUT_SECONDS = 30.0
SHA_PATTERN = re.compile(r"\A[0-9a-f]{40}([0-9a-f]{24})?\Z")


class GitClientError(GitError):
    default_message = "Git operation failed."


class GitTimeoutError(GitClientError):
    default_message = "Git command timed out."


class GitRefNotFoundError(GitClientError):
    default_message = "Git reference was not found."


class GitMergeBaseError(GitClientError):
    default_message = "Merge base could not be resolved."


class GitShallowCloneError(GitClientError):
    default_message = "Merge base unavailable in shallow clone."


def read_timeout_seconds(raw_value: object = None) -> float:
    if raw_value is None:
        raw_value = os.environ.get("GIT_COMMAND_TIMEOUT")
    if raw_value is None or str(raw_value).strip() == "":
        return DEFAULT_TIMEOUT_SECONDS
    try:
        timeout = float(raw_value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if timeout <= 0:
        return DEFAULT_TIMEOUT_SECONDS
    return timeout


def validate_ref_token(ref: object) -> str:
    if not isinstance(ref, str):
        raise GitClientError("Invalid git reference")
    if ref == "" or ref.strip() != ref:
        raise GitClientError("Invalid git reference")
    if "\0" in ref or "\n" in ref or "\r" in ref:
        raise GitClientError("Invalid git reference")
    if ref.startswith("-"):
        raise GitClientError("Invalid git reference")
    return ref


def validate_branch_name(branch: object) -> str:
    safe_branch = validate_ref_token(branch)
    if (
        ".." in safe_branch
        or safe_branch.startswith("/")
        or safe_branch.endswith("/")
        or "//" in safe_branch
    ):
        raise GitClientError("Invalid git reference")
    return safe_branch


def validate_pathspec(path: object) -> str:
    if not isinstance(path, str) or path == "":
        raise GitClientError("Invalid file path")
    if "\0" in path:
        raise GitClientError("Invalid file path")
    return path


def validate_line_number(line_number: object) -> int:
    if isinstance(line_number, bool) or not isinstance(line_number, int):
        raise GitClientError("Invalid line number")
    if line_number < 1:
        raise GitClientError("Invalid line number")
    return line_number


class GitClient:
    def __init__(
        self,
        cwd: str | Path | None = None,
        timeout: float | None = None,
        git_bin: str = "git",
    ) -> None:
        self.cwd = str(cwd) if cwd is not None else None
        self.timeout = read_timeout_seconds() if timeout is None else float(timeout)
        self.git_bin = git_bin

    def resolve_commit(self, ref: str) -> str:
        safe_ref = validate_ref_token(ref)
        try:
            stdout = self._stdout(
                ["rev-parse", "--verify", "--end-of-options", safe_ref + "^{commit}"]
            )
        except GitTimeoutError:
            raise
        except GitClientError as exc:
            raise GitRefNotFoundError("Git reference was not found") from exc
        sha = stdout.strip()
        if not SHA_PATTERN.fullmatch(sha):
            raise GitClientError("Git command failed")
        return sha

    def resolve_first_commit(self, refs: Iterable[str]) -> str:
        last_error: GitRefNotFoundError | None = None
        for ref in refs:
            try:
                return self.resolve_commit(ref)
            except GitRefNotFoundError as exc:
                last_error = exc
        raise GitRefNotFoundError("Git reference was not found") from last_error

    def resolve_branch_tip(self, branch: str) -> str:
        if branch == "HEAD":
            return self.resolve_first_commit(["HEAD", "origin/HEAD"])
        safe_branch = validate_branch_name(branch)
        return self.resolve_first_commit(["origin/" + safe_branch, safe_branch])

    def merge_base(self, base_sha: str, head_sha: str) -> str:
        base = self._require_sha(base_sha)
        head = self._require_sha(head_sha)
        try:
            stdout = self._stdout(["merge-base", base, head])
        except GitTimeoutError:
            raise
        except GitClientError as exc:
            if self.is_shallow_repository():
                raise GitShallowCloneError(
                    "Merge base unavailable in shallow clone"
                ) from exc
            raise GitMergeBaseError("Merge base could not be resolved") from exc
        sha = stdout.strip()
        if not SHA_PATTERN.fullmatch(sha):
            raise GitMergeBaseError("Merge base could not be resolved")
        return sha

    def is_shallow_repository(self) -> bool:
        stdout = self._stdout(["rev-parse", "--is-shallow-repository"])
        return stdout.strip() == "true"

    def is_detached_head(self) -> bool:
        try:
            self._stdout(["symbolic-ref", "-q", "HEAD"])
            return False
        except GitTimeoutError:
            raise
        except GitClientError:
            return True

    def diff_name_only(
        self,
        base_sha: str,
        target_sha: str,
        diff_filter: str,
    ) -> list[str]:
        revision_range = self._revision_range(base_sha, target_sha)
        stdout = self._stdout(
            [
                "diff",
                "--name-only",
                "-z",
                "--no-ext-diff",
                "--no-textconv",
                "--diff-filter=" + diff_filter,
                revision_range,
            ]
        )
        return [path for path in stdout.split("\0") if path]

    def diff_text(
        self,
        base_sha: str,
        target_sha: str,
        path: str,
        unified: int | None = None,
    ) -> str:
        revision_range = self._revision_range(base_sha, target_sha)
        command = ["diff", "--no-ext-diff", "--no-textconv"]
        if unified is not None:
            command.append("--unified=" + str(int(unified)))
        command.extend([revision_range, "--", validate_pathspec(path)])
        return self._stdout(command)

    def blame_author(self, path: str, line_number: int) -> str:
        safe_path = validate_pathspec(path)
        safe_line = validate_line_number(line_number)
        stdout = self._stdout(
            [
                "blame",
                "--no-textconv",
                "-L",
                f"{safe_line},{safe_line}",
                "--porcelain",
                "--",
                safe_path,
            ]
        )
        for line in stdout.splitlines():
            if line.startswith("author "):
                author = line[len("author "):]
                return author if author else "Unknown"
        return "Unknown"

    def log_subjects(self, base_sha: str, target_sha: str) -> list[str]:
        revision_range = self._revision_range(base_sha, target_sha)
        stdout = self._stdout(["log", "--pretty=format:%s", revision_range])
        if stdout == "":
            return []
        return stdout.splitlines()

    def _revision_range(self, base_sha: str, target_sha: str) -> str:
        base = self._require_sha(base_sha)
        target = self._require_sha(target_sha)
        return f"{base}..{target}"

    def _require_sha(self, value: object) -> str:
        if not isinstance(value, str) or not SHA_PATTERN.fullmatch(value):
            raise GitClientError("Invalid git reference")
        return value

    def _stdout(self, args: Sequence[str]) -> str:
        _, stdout = self._run(args)
        return stdout

    def _run(
        self,
        args: Sequence[str],
        allowed_returncodes: tuple[int, ...] = (0,),
    ) -> tuple[int, str]:
        command = [
            self.git_bin,
            "--no-pager",
            "-c",
            "diff.external=",
            *args,
        ]
        try:
            completed = subprocess.run(
                command,
                cwd=self.cwd,
                env=self._environment(),
                capture_output=True,
                timeout=self.timeout,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitTimeoutError("Git command timed out") from exc
        except OSError as exc:
            raise GitClientError("Git command failed") from exc

        if completed.returncode not in allowed_returncodes:
            raise GitClientError("Git command failed")

        try:
            stdout = completed.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitClientError("Git command failed") from exc
        return completed.returncode, stdout

    def _environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["GIT_LITERAL_PATHSPECS"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_PAGER"] = "cat"
        env.pop("GIT_EXTERNAL_DIFF", None)
        return env
