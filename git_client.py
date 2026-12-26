import os
import re
import subprocess


DEFAULT_TIMEOUT_SECONDS = 30.0
SHA_PATTERN = re.compile(r"\A[0-9a-f]{40}([0-9a-f]{24})?\Z")


class GitClientError(Exception):
    pass


class GitTimeoutError(GitClientError):
    pass


def read_timeout_seconds(raw_value=None):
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


def validate_ref_token(ref):
    if not isinstance(ref, str):
        raise GitClientError("Invalid git reference")
    if ref == "" or ref.strip() != ref:
        raise GitClientError("Invalid git reference")
    if "\0" in ref or "\n" in ref or "\r" in ref:
        raise GitClientError("Invalid git reference")
    if ref.startswith("-"):
        raise GitClientError("Invalid git reference")
    return ref


def validate_branch_name(branch):
    branch = validate_ref_token(branch)
    if ".." in branch or branch.startswith("/") or branch.endswith("/") or "//" in branch:
        raise GitClientError("Invalid git reference")
    return branch


def validate_pathspec(path):
    if not isinstance(path, str) or path == "":
        raise GitClientError("Invalid file path")
    if "\0" in path:
        raise GitClientError("Invalid file path")
    return path


def validate_line_number(line_number):
    if isinstance(line_number, bool) or not isinstance(line_number, int):
        raise GitClientError("Invalid line number")
    if line_number < 1:
        raise GitClientError("Invalid line number")
    return line_number


class GitClient:
    def __init__(self, cwd=None, timeout=None, git_bin="git"):
        self.cwd = cwd
        self.timeout = read_timeout_seconds() if timeout is None else float(timeout)
        self.git_bin = git_bin

    def resolve_commit(self, ref):
        safe_ref = validate_ref_token(ref)
        stdout = self._stdout(
            ["rev-parse", "--verify", "--end-of-options", safe_ref + "^{commit}"]
        )
        sha = stdout.strip()
        if not SHA_PATTERN.fullmatch(sha):
            raise GitClientError("Git command failed")
        return sha

    def resolve_origin_branch(self, branch):
        safe_branch = validate_branch_name(branch)
        return self.resolve_commit("origin/" + safe_branch)

    def diff_name_only(self, base_sha, target_sha, diff_filter, three_dot):
        revision_range = self._revision_range(base_sha, target_sha, three_dot)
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

    def diff_text(self, base_sha, target_sha, path, three_dot, unified=None):
        revision_range = self._revision_range(base_sha, target_sha, three_dot)
        command = ["diff", "--no-ext-diff", "--no-textconv"]
        if unified is not None:
            command.append("--unified=" + str(int(unified)))
        command.extend([revision_range, "--", validate_pathspec(path)])
        return self._stdout(command)

    def diff_is_quiet(self, base_sha, target_sha, path, three_dot):
        revision_range = self._revision_range(base_sha, target_sha, three_dot)
        returncode, _ = self._run(
            [
                "diff",
                "--quiet",
                "--no-ext-diff",
                "--no-textconv",
                revision_range,
                "--",
                validate_pathspec(path),
            ],
            allowed_returncodes=(0, 1),
        )
        return returncode == 0

    def blame_author(self, path, line_number):
        safe_path = validate_pathspec(path)
        safe_line = validate_line_number(line_number)
        stdout = self._stdout(
            [
                "blame",
                "--no-textconv",
                "-L",
                str(safe_line) + "," + str(safe_line),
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

    def log_subjects(self, base_sha, target_sha):
        revision_range = self._revision_range(base_sha, target_sha, False)
        stdout = self._stdout(["log", "--pretty=format:%s", revision_range])
        if stdout == "":
            return []
        return stdout.splitlines()

    def _revision_range(self, base_sha, target_sha, three_dot):
        base = self._require_sha(base_sha)
        target = self._require_sha(target_sha)
        separator = "..." if three_dot else ".."
        return base + separator + target

    def _require_sha(self, value):
        if not isinstance(value, str) or not SHA_PATTERN.fullmatch(value):
            raise GitClientError("Invalid git reference")
        return value

    def _stdout(self, args):
        _, stdout = self._run(args)
        return stdout

    def _run(self, args, allowed_returncodes=(0,)):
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

    def _environment(self):
        env = os.environ.copy()
        env["GIT_LITERAL_PATHSPECS"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_PAGER"] = "cat"
        env.pop("GIT_EXTERNAL_DIFF", None)
        return env
