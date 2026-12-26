def test_added_line_is_rendered_with_new_line_number(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"demo\"\nversion = 2\n")
    commit = git_repo.commit_all("add version", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert "🟢 Line 2 Added by Feature Author:" in changes
    assert "version = 2" in changes
    assert "Deleted by" not in changes


def test_deleted_line_is_rendered_with_old_line_number(git_repo, notifier):
    git_repo.write("app.toml", "keep = true\nremove = true\n")
    git_repo.commit_all("add two lines", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "keep = true\n")
    commit = git_repo.commit_all("remove second line", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert "🔴 Line 2 Deleted by" in changes
    assert "remove = true" in changes


def test_new_file_lists_each_added_line(git_repo, notifier):
    git_repo.start_branch("feature/xyz")
    git_repo.write("fresh.toml", "one = 1\ntwo = 2\n")
    commit = git_repo.commit_all("add fresh toml", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("fresh.toml", "development", commit)

    assert "🟢 Line 1 Added by Feature Author:" in changes
    assert "one = 1" in changes
    assert "🟢 Line 2 Added by Feature Author:" in changes
    assert "two = 2" in changes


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

    deleted_at = changes.index("🔴 Line 1 Deleted by")
    added_at = changes.index("🟢 Line 1 Added by Feature Author:")
    assert deleted_at < added_at
    assert "name = \"old\"" in changes
    assert "name = \"new\"" in changes


def test_multiple_hunks_keep_independent_line_numbers(git_repo, notifier):
    git_repo.write("app.toml", "a = 1\nb = 2\nc = 3\nd = 4\n")
    git_repo.commit_all("add four lines", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "a = 10\nb = 2\nc = 3\nd = 40\n")
    commit = git_repo.commit_all("edit first and last", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert "Line 1 Deleted by" in changes
    assert "Line 1 Added by Feature Author:" in changes
    assert "a = 10" in changes
    assert "Line 4 Deleted by" in changes
    assert "Line 4 Added by Feature Author:" in changes
    assert "d = 40" in changes


def test_invalid_commit_returns_diff_failed(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    changes = notifier.get_changed_lines("app.toml", "not-a-commit", "HEAD")

    assert changes == "Diff failed"


def test_html_special_characters_are_emitted_without_escaping(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"<script>alert(1)</script>\"\n")
    commit = git_repo.commit_all("inject markup", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert "<script>alert(1)</script>" in changes
    assert "&lt;script&gt;" not in changes


def test_rename_diff_against_base_treats_destination_as_new_file(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.run("mv", "app.toml", "renamed.toml")
    commit = git_repo.commit_all("rename toml", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("renamed.toml", "development", commit)

    assert "🟢 Line 1 Added by Base Author:" in changes
    assert "name = \"demo\"" in changes
