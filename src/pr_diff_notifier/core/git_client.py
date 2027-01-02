from __future__ import annotations

import math
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

from pr_diff_notifier.core.errors import GitError
from pr_diff_notifier.core.models import ChangedFileEntry, FileChangeStatus

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_OUTPUT_BYTES = 10 * 1024 * 1024
DEFAULT_DIFF_FILTER = "AMDRCT"
DEFAULT_RENAME_THRESHOLD = 50
DEFAULT_COPY_THRESHOLD = 50
DEFAULT_FIND_COPIES_HARDER = True

COPY_DETECTION_HARDER = "harder"
COPY_DETECTION_MODIFIED = "modified"
COPY_DETECTION_OFF = "off"
DEFAULT_COPY_DETECTION = COPY_DETECTION_HARDER
VALID_COPY_DETECTION_MODES = frozenset(
    {COPY_DETECTION_HARDER, COPY_DETECTION_MODIFIED, COPY_DETECTION_OFF}
)

SHA_PATTERN = re.compile(r"\A[0-9a-f]{40}([0-9a-f]{24})?\Z")
_READ_CHUNK_BYTES = 65536
BINARY_SNIFF_BYTES = 8000


class GitClientError(GitError):
    default_message = "Git operation failed."


class GitTimeoutError(GitClientError):
    default_message = "Git command timed out."


class GitOutputLimitError(GitClientError):
    default_message = "Git output exceeded configured size limit."


class GitNotFoundError(GitClientError):
    default_message = "Git executable is not available."


class GitRepositoryError(GitClientError):
    default_message = "Path is not a valid Git repository."


class GitRefNotFoundError(GitClientError):
    default_message = "Git reference was not found."


class GitMergeBaseError(GitClientError):
    default_message = "Merge base could not be resolved."


class GitShallowCloneError(GitClientError):
    default_message = "Merge base unavailable in shallow clone."


def validate_timeout_seconds(value: object) -> float:
    if isinstance(value, bool):
        raise GitClientError("Invalid Git timeout")
    try:
        timeout = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise GitClientError("Invalid Git timeout") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise GitClientError("Invalid Git timeout")
    return timeout


def read_timeout_seconds(raw_value: object = None) -> float:
    if raw_value is None:
        raw_value = os.environ.get("GIT_COMMAND_TIMEOUT")
    if raw_value is None or str(raw_value).strip() == "":
        return DEFAULT_TIMEOUT_SECONDS
    if isinstance(raw_value, bool):
        return DEFAULT_TIMEOUT_SECONDS
    try:
        timeout = float(raw_value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if not math.isfinite(timeout) or timeout <= 0:
        return DEFAULT_TIMEOUT_SECONDS
    return timeout


def read_max_output_bytes(raw_value: object = None) -> int:
    if raw_value is None:
        raw_value = os.environ.get("GIT_MAX_OUTPUT_BYTES")
    if raw_value is None or str(raw_value).strip() == "":
        return DEFAULT_MAX_OUTPUT_BYTES
    try:
        limit = int(str(raw_value).strip())
    except (TypeError, ValueError):
        return DEFAULT_MAX_OUTPUT_BYTES
    if limit <= 0:
        return DEFAULT_MAX_OUTPUT_BYTES
    return limit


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


def validate_similarity_threshold(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise GitClientError("Invalid similarity threshold")
    if not (0 <= value <= 100):
        raise GitClientError("Invalid similarity threshold")
    return value


def validate_copy_detection_mode(mode: object) -> str:
    if not isinstance(mode, str):
        raise GitClientError("Invalid copy detection mode")
    normalized = mode.strip().lower()
    if normalized not in VALID_COPY_DETECTION_MODES:
        raise GitClientError("Invalid copy detection mode")
    return normalized


def parse_name_status_z(output: str) -> list[ChangedFileEntry]:
    if not output:
        return []

    tokens = output.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()

    entries: list[ChangedFileEntry] = []
    index = 0
    total = len(tokens)
    while index < total:
        status_token = tokens[index]
        index += 1
        try:
            status, similarity = FileChangeStatus.from_git_code(status_token)
        except ValueError as exc:
            raise GitClientError("Invalid git diff name-status output") from exc

        if status in (FileChangeStatus.RENAMED, FileChangeStatus.COPIED):
            if index + 1 >= total:
                raise GitClientError("Truncated git diff name-status output")
            old_path = tokens[index]
            new_path = tokens[index + 1]
            index += 2
            if not old_path or not new_path:
                raise GitClientError("Invalid empty path in git diff name-status output")
            entries.append(
                ChangedFileEntry(
                    status=status,
                    old_path=old_path,
                    new_path=new_path,
                    similarity=similarity,
                )
            )
            continue

        if index >= total:
            raise GitClientError("Truncated git diff name-status output")
        path = tokens[index]
        index += 1
        if not path:
            raise GitClientError("Invalid empty path in git diff name-status output")

        if status is FileChangeStatus.ADDED:
            old_path, new_path = None, path
        elif status is FileChangeStatus.DELETED:
            old_path, new_path = path, None
        else:
            old_path, new_path = path, path

        entries.append(
            ChangedFileEntry(
                status=status,
                old_path=old_path,
                new_path=new_path,
                similarity=similarity,
            )
        )

    return entries


def _resolve_copy_flags(
    copy_threshold: int,
    copy_detection: str,
    find_copies_harder: bool | None,
) -> list[str]:
    if find_copies_harder is not None:
        effective_mode = COPY_DETECTION_HARDER if find_copies_harder else COPY_DETECTION_MODIFIED
    else:
        effective_mode = validate_copy_detection_mode(copy_detection)

    if effective_mode == COPY_DETECTION_OFF:
        return []
    safe_copy = validate_similarity_threshold(copy_threshold)
    flags = [f"-C{safe_copy}%"]
    if effective_mode == COPY_DETECTION_HARDER:
        flags.append("--find-copies-harder")
    return flags


class GitClient:
    def __init__(
        self,
        cwd: str | Path | None = None,
        timeout: float | None = None,
        git_bin: str = "git",
        max_output_bytes: int | None = None,
    ) -> None:
        self.cwd = str(cwd) if cwd is not None else None
        self.timeout = (
            read_timeout_seconds()
            if timeout is None
            else validate_timeout_seconds(timeout)
        )
        self.git_bin = git_bin
        resolved_max = (
            read_max_output_bytes()
            if max_output_bytes is None
            else int(max_output_bytes)
        )
        if resolved_max <= 0:
            raise GitClientError("Invalid Git output limit")
        self.max_output_bytes = resolved_max

    def resolve_commit(self, ref: str) -> str:
        safe_ref = validate_ref_token(ref)
        try:
            stdout = self._stdout(
                ["rev-parse", "--verify", "--end-of-options", safe_ref + "^{commit}"]
            )
        except (GitNotFoundError, GitTimeoutError, GitOutputLimitError):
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
        except (GitNotFoundError, GitTimeoutError, GitOutputLimitError):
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
        except (GitNotFoundError, GitTimeoutError, GitOutputLimitError):
            raise
        except GitClientError:
            return True

    def diff_name_status(
        self,
        base_sha: str,
        target_sha: str,
        *,
        diff_filter: str = DEFAULT_DIFF_FILTER,
        rename_threshold: int = DEFAULT_RENAME_THRESHOLD,
        copy_threshold: int = DEFAULT_COPY_THRESHOLD,
        copy_detection: str = DEFAULT_COPY_DETECTION,
        find_copies_harder: bool | None = None,
    ) -> list[ChangedFileEntry]:
        revision_range = self._revision_range(base_sha, target_sha)
        safe_rename = validate_similarity_threshold(rename_threshold)
        command = [
            "diff",
            "--name-status",
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            f"-M{safe_rename}%",
            *_resolve_copy_flags(copy_threshold, copy_detection, find_copies_harder),
            f"--diff-filter={diff_filter}",
            revision_range,
        ]
        stdout = self._stdout(command)
        return parse_name_status_z(stdout)

    def diff_text(
        self,
        base_sha: str,
        target_sha: str,
        path: str,
        unified: int | None = None,
        *,
        old_path: str | None = None,
        rename_threshold: int = DEFAULT_RENAME_THRESHOLD,
        copy_threshold: int = DEFAULT_COPY_THRESHOLD,
        copy_detection: str = DEFAULT_COPY_DETECTION,
        find_copies_harder: bool | None = None,
        max_output_bytes: int | None = None,
        force_text: bool = True,
    ) -> str:
        revision_range = self._revision_range(base_sha, target_sha)
        command = ["diff", "--no-ext-diff", "--no-textconv"]
        if force_text:
            command.append("--text")
        if unified is not None:
            command.append(f"--unified={int(unified)}")

        safe_path = validate_pathspec(path)
        if old_path is not None and old_path != safe_path:
            safe_old = validate_pathspec(old_path)
            safe_rename = validate_similarity_threshold(rename_threshold)
            command.append(f"-M{safe_rename}%")
            command.extend(
                _resolve_copy_flags(copy_threshold, copy_detection, find_copies_harder)
            )
            command.extend([revision_range, "--", safe_old, safe_path])
        else:
            command.extend([revision_range, "--", safe_path])

        _, stdout = self._run(
            command,
            decode_errors="replace",
            max_output_bytes=max_output_bytes,
        )
        return stdout

    def blame_file_porcelain(self, commit_sha: str, path: str) -> str:
        sha = self._require_sha(commit_sha)
        safe_path = validate_pathspec(path)
        _, stdout = self._run(
            [
                "blame",
                "--no-textconv",
                "--porcelain",
                sha,
                "--",
                safe_path,
            ],
            decode_errors="replace",
        )
        return stdout

    def blame_author(
        self,
        path: str,
        line_number: int,
        *,
        commit_sha: str | None = None,
    ) -> str:
        safe_path = validate_pathspec(path)
        safe_line = validate_line_number(line_number)
        command = [
            "blame",
            "--no-textconv",
            "-L",
            f"{safe_line},{safe_line}",
            "--porcelain",
        ]
        if commit_sha is not None:
            command.append(self._require_sha(commit_sha))
        command.extend(["--", safe_path])
        _, stdout = self._run(command, decode_errors="replace")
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

    def inspect_tree_entry(
        self,
        commit_sha: str,
        path: str,
    ) -> tuple[str, str, str] | None:
        sha = self._require_sha(commit_sha)
        safe_path = validate_pathspec(path)
        if safe_path.startswith("/"):
            raise GitClientError("Invalid file path")

        ls_stdout = self._stdout(["ls-tree", "-z", sha, "--", safe_path])
        if not ls_stdout:
            return None

        records = [item for item in ls_stdout.split("\0") if item]
        if len(records) != 1 or "\t" not in records[0]:
            raise GitClientError("Invalid git tree entry")
        header, entry_path = records[0].split("\t", 1)
        if entry_path != safe_path:
            return None

        header_parts = header.split(" ")
        if len(header_parts) != 3:
            raise GitClientError("Invalid git tree entry")
        mode, obj_type, object_sha = header_parts
        return mode, obj_type, self._require_sha(object_sha)

    def blob_metadata(
        self,
        commit_sha: str,
        path: str,
    ) -> tuple[str, str, int, bool] | None:
        """Inspect commit-pinned blob mode, SHA, byte size, and deterministic binary flag.

        Binary classification checks only the first BINARY_SNIFF_BYTES (8000 bytes) of the
        commit-pinned blob for a NUL byte, completely independent of working-tree
        .gitattributes or mutable Git configuration.
        """
        entry = self.inspect_tree_entry(commit_sha, path)
        if entry is None:
            return None
        mode, obj_type, object_sha = entry
        if obj_type != "blob":
            return mode, object_sha, 0, False

        size_stdout = self._stdout(["cat-file", "-s", object_sha]).strip()
        try:
            size_bytes = int(size_stdout)
        except ValueError as exc:
            raise GitClientError("Invalid git blob size") from exc
        if size_bytes <= 0:
            return mode, object_sha, 0, False

        _, sample = self._run(
            ["cat-file", "blob", object_sha],
            decode_errors="latin-1",
            max_output_bytes=BINARY_SNIFF_BYTES,
            stop_at_limit=True,
        )
        is_binary = "\x00" in sample
        return mode, object_sha, size_bytes, is_binary

    def read_blob_text(
        self,
        commit_sha: str,
        path: str,
        *,
        max_bytes: int | None = None,
    ) -> str | None:
        safe_path = validate_pathspec(path)
        if safe_path.startswith("/") or "\n" in safe_path or "\r" in safe_path:
            raise GitClientError("Invalid file path")

        entry = self.inspect_tree_entry(commit_sha, safe_path)
        if entry is None:
            return None
        mode, obj_type, blob_sha = entry
        if obj_type != "blob" or mode not in ("100644", "100755"):
            raise GitClientError("Configuration path in Git commit must be a regular file.")

        _, content = self._run(
            ["cat-file", "blob", blob_sha],
            decode_errors="strict",
            max_output_bytes=max_bytes,
        )
        return content

    def ensure_repository(self) -> None:
        try:
            git_dir = self._stdout(["rev-parse", "--git-dir"]).strip()
        except (GitNotFoundError, GitTimeoutError, GitOutputLimitError):
            raise
        except GitClientError as exc:
            raise GitRepositoryError("Path is not a valid Git repository.") from exc
        if not git_dir:
            raise GitRepositoryError("Path is not a valid Git repository.")

    def worktree_root(self) -> str:
        """Resolve the top-level Git worktree root for the current working directory."""
        self.ensure_repository()
        try:
            top_level = self._stdout(["rev-parse", "--show-toplevel"]).strip()
        except (GitNotFoundError, GitTimeoutError, GitOutputLimitError):
            raise
        except GitClientError as exc:
            raise GitRepositoryError("Path is not inside a Git worktree.") from exc
        if not top_level:
            raise GitRepositoryError("Path is not inside a Git worktree.")
        return os.path.abspath(top_level)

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
        decode_errors: str = "strict",
        max_output_bytes: int | None = None,
        stop_at_limit: bool = False,
    ) -> tuple[int, str]:
        command = [
            self.git_bin,
            "--no-pager",
            "-c",
            "diff.external=",
            "-c",
            f"core.attributesFile={os.devnull}",
            "-c",
            "diff.mnemonicPrefix=false",
            "-c",
            "diff.noprefix=false",
            "-c",
            "diff.algorithm=myers",
            "-c",
            "core.autocrlf=false",
            *args,
        ]
        byte_limit = self.max_output_bytes if max_output_bytes is None else int(max_output_bytes)
        if byte_limit <= 0:
            raise GitClientError("Invalid Git output limit")

        deadline = time.monotonic() + self.timeout
        chunks: list[bytes] = []
        exceeded_limit = threading.Event()
        stopped_early = threading.Event()
        read_error: list[BaseException] = []

        def _terminate(proc: subprocess.Popen[bytes]) -> None:
            try:
                if proc.poll() is None:
                    if os.name != "nt" and hasattr(os, "killpg"):
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        except OSError:
                            proc.kill()
                    else:
                        proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass

        popen_kwargs: dict[str, object] = {
            "cwd": self.cwd,
            "env": self._environment(),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "shell": False,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            process = subprocess.Popen(command, **popen_kwargs)  # type: ignore[arg-type]
        except subprocess.TimeoutExpired as exc:
            raise GitTimeoutError("Git command timed out") from exc
        except FileNotFoundError as exc:
            raise GitNotFoundError("Git executable is not available.") from exc
        except OSError as exc:
            raise GitClientError("Git command failed") from exc

        assert process.stdout is not None
        stdout_pipe = process.stdout

        def _reader() -> None:
            total_bytes = 0
            try:
                while True:
                    chunk_size = (
                        min(_READ_CHUNK_BYTES, byte_limit - total_bytes)
                        if stop_at_limit
                        else _READ_CHUNK_BYTES
                    )
                    if stop_at_limit and chunk_size <= 0:
                        stopped_early.set()
                        _terminate(process)
                        break
                    data = stdout_pipe.read(chunk_size)
                    if not data:
                        break
                    total_bytes += len(data)
                    if total_bytes > byte_limit:
                        if stop_at_limit:
                            chunks.append(data[: byte_limit - (total_bytes - len(data))])
                            stopped_early.set()
                        else:
                            exceeded_limit.set()
                        _terminate(process)
                        break
                    chunks.append(data)
                    if stop_at_limit and total_bytes >= byte_limit:
                        stopped_early.set()
                        _terminate(process)
                        break
            except OSError as exc:
                if not exceeded_limit.is_set() and not stopped_early.is_set():
                    read_error.append(exc)
            except BaseException as exc:
                read_error.append(exc)

        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()

        try:
            remaining = max(0.0, deadline - time.monotonic())
            reader.join(timeout=remaining)
            if reader.is_alive():
                _terminate(process)
                reader.join(timeout=0.5)
                raise GitTimeoutError("Git command timed out")

            if exceeded_limit.is_set():
                _terminate(process)
                raise GitOutputLimitError("Git output exceeded configured size limit.")

            if read_error:
                _terminate(process)
                raise GitClientError("Git command failed") from read_error[0]

            if stopped_early.is_set():
                _terminate(process)
                returncode = 0
            else:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    returncode = process.wait(timeout=remaining)
                except subprocess.TimeoutExpired as exc:
                    _terminate(process)
                    raise GitTimeoutError("Git command timed out") from exc
        except (GitTimeoutError, GitOutputLimitError, GitNotFoundError, GitClientError):
            _terminate(process)
            raise
        finally:
            if process.poll() is None:
                _terminate(process)
            reader.join(timeout=0.2)
            if not reader.is_alive():
                try:
                    stdout_pipe.close()
                except OSError:
                    pass

        if not stopped_early.is_set() and returncode not in allowed_returncodes:
            raise GitClientError("Git command failed")

        raw_stdout = b"".join(chunks)
        if decode_errors == "latin-1":
            return returncode, raw_stdout.decode("latin-1")
        try:
            stdout = raw_stdout.decode("utf-8", errors=decode_errors)
        except UnicodeDecodeError as exc:
            raise GitClientError("Git command failed") from exc
        return returncode, stdout

    def _environment(self) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_")
        }
        env["GIT_LITERAL_PATHSPECS"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_PAGER"] = "cat"
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_OPTIONAL_LOCKS"] = "0"
        return env
