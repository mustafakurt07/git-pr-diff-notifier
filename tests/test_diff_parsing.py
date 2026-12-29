import pytest

from pr_diff_notifier.core.errors import AnalysisError


def _contents(change):
    return [line.content for line in change.lines]


def _kinds(change):
    return [line.kind for line in change.lines]


def test_added_line_is_rendered_with_new_line_number(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"demo\"\nversion = 2\n")
    commit = git_repo.commit_all("add version", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert changes.lines[0].kind == "added"
    assert changes.lines[0].line_number == 2
    assert changes.lines[0].author == "Feature Author"
    assert changes.lines[0].content == "version = 2"
    assert "deleted" not in _kinds(changes)


def test_deleted_line_is_rendered_with_old_line_number(git_repo, notifier):
    git_repo.write("app.toml", "keep = true\nremove = true\n")
    git_repo.commit_all("add two lines", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "keep = true\n")
    commit = git_repo.commit_all("remove second line", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert changes.lines[0].kind == "deleted"
    assert changes.lines[0].line_number == 2
    assert changes.lines[0].content == "remove = true"


def test_new_file_lists_each_added_line(git_repo, notifier):
    git_repo.start_branch("feature/xyz")
    git_repo.write("fresh.toml", "one = 1\ntwo = 2\n")
    commit = git_repo.commit_all("add fresh toml", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("fresh.toml", "development", commit)

    assert [line.line_number for line in changes.lines] == [1, 2]
    assert _contents(changes) == ["one = 1", "two = 2"]
    assert all(line.author == "Feature Author" for line in changes.lines)


def test_unchanged_file_returns_none(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    commit = git_repo.commit_all("add toml", "Base Author", "base@example.com")

    changes = notifier.get_changed_lines("app.toml", commit, commit)

    assert changes is None


def test_replacement_emits_delete_then_add(git_repo, notifier):
    git_repo.write("app.toml", "name = \"old\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"new\"\n")
    commit = git_repo.commit_all("replace name", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert _kinds(changes) == ["deleted", "added"]
    assert _contents(changes) == ['name = "old"', 'name = "new"']
    assert changes.lines[1].author == "Feature Author"


def test_multiple_hunks_keep_independent_line_numbers(git_repo, notifier):
    git_repo.write("app.toml", "a = 1\nb = 2\nc = 3\nd = 4\n")
    git_repo.commit_all("add four lines", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "a = 10\nb = 2\nc = 3\nd = 40\n")
    commit = git_repo.commit_all("edit first and last", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)
    added = [line for line in changes.lines if line.kind == "added"]

    assert any(line.line_number == 1 and line.content == "a = 10" for line in added)
    assert any(line.line_number == 4 and line.content == "d = 40" for line in added)
    assert all(line.author == "Feature Author" for line in added)


def test_invalid_commit_returns_diff_failed(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    with pytest.raises(AnalysisError):
        notifier.get_changed_lines("app.toml", "not-a-commit", "HEAD")


def test_html_special_characters_remain_raw_in_analysis(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"<script>alert(1)</script>\"\n")
    commit = git_repo.commit_all("inject markup", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert any("<script>alert(1)</script>" in line.content for line in changes.lines)
    assert all("&lt;script&gt;" not in line.content for line in changes.lines)


def test_pure_rename_preserves_metadata_without_spurious_added_lines(git_repo, notifier):
    from pr_diff_notifier.core.models import FileChangeStatus

    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.run("mv", "app.toml", "renamed.toml")
    commit = git_repo.commit_all("rename toml", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("renamed.toml", "development", commit)

    assert changes.status is FileChangeStatus.RENAMED
    assert changes.old_path == "app.toml"
    assert changes.new_path == "renamed.toml"
    assert changes.similarity == 100
    assert changes.lines == ()
