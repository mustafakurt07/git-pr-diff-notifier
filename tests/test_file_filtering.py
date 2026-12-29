import pytest

DEFAULT_EXTENSIONS = ["toml", "kts", "gradle", "pro"]


def _prepare_mixed_changes(git_repo):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.write("notes.txt", "hello\n")
    git_repo.write("build-logic/plugin.txt", "logic\n")
    git_repo.write("settings.gradle.kts", "rootProject.name = \"demo\"\n")
    git_repo.commit_all("add tracked files", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"demo\"\nversion = 2\n")
    git_repo.write("notes.txt", "hello\nworld\n")
    git_repo.write("build-logic/plugin.txt", "logic-changed\n")
    git_repo.write("settings.gradle.kts", "rootProject.name = \"demo-app\"\n")
    git_repo.write("module.gradle", "plugins {}\n")
    git_repo.write("rules.pro", "-keep class demo.** { *; }\n")
    git_repo.commit_all("change mixed files", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()


def test_includes_files_matching_requested_extensions(git_repo, notifier):
    _prepare_mixed_changes(git_repo)

    changed = notifier.get_changed_files(DEFAULT_EXTENSIONS, "development", "feature/xyz")

    assert "app.toml" in changed
    assert "settings.gradle.kts" in changed
    assert "module.gradle" in changed
    assert "rules.pro" in changed


def test_excludes_files_that_do_not_match_extensions(git_repo, notifier):
    _prepare_mixed_changes(git_repo)

    changed = notifier.get_changed_files(DEFAULT_EXTENSIONS, "development", "feature/xyz")

    assert "notes.txt" not in changed
    assert "README.md" not in changed


def test_includes_build_logic_paths_regardless_of_extension(git_repo, notifier):
    _prepare_mixed_changes(git_repo)

    changed = notifier.get_changed_files(DEFAULT_EXTENSIONS, "development", "feature/xyz")

    assert "build-logic/plugin.txt" in changed


def test_custom_extension_list_limits_results(git_repo, notifier):
    _prepare_mixed_changes(git_repo)

    changed = notifier.get_changed_files(["txt"], "development", "feature/xyz")

    assert "notes.txt" in changed
    assert "build-logic/plugin.txt" in changed
    assert "app.toml" not in changed


def test_dotted_extension_matches_same_suffix(git_repo, notifier):
    _prepare_mixed_changes(git_repo)

    changed = notifier.get_changed_files([".toml"], "development", "feature/xyz")

    assert "app.toml" in changed
    assert "settings.gradle.kts" not in changed


def test_exact_normalized_suffix_excludes_non_extension_match(git_repo, notifier):
    git_repo.write("mytoml", "plain\n")
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add suffix files", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write("mytoml", "plain\nchanged\n")
    git_repo.write("app.toml", "name = \"changed\"\n")
    git_repo.commit_all("edit suffix files", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml", ""], "development", "feature/xyz")

    assert "app.toml" in changed
    assert "mytoml" not in changed


def test_deleted_files_are_included_in_changed_files(git_repo, notifier):
    git_repo.write("obsolete.toml", "gone = true\n")
    git_repo.write("keep.toml", "keep = true\n")
    git_repo.commit_all("add toml files", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.delete("obsolete.toml")
    git_repo.write("keep.toml", "keep = false\n")
    git_repo.commit_all("delete obsolete toml", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")

    assert "keep.toml" in changed
    assert "obsolete.toml" in changed


def test_rename_reports_destination_path(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.run("mv", "app.toml", "renamed.toml")
    git_repo.commit_all("rename toml", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")

    assert "renamed.toml" in changed
    assert "app.toml" not in changed


def test_missing_origin_branch_raises_analysis_error(git_repo, notifier):
    from pr_diff_notifier.core.errors import AnalysisError

    with pytest.raises(AnalysisError):
        notifier.get_changed_files(["toml"], "missing-base", "feature/xyz")


def test_unchanged_matching_file_is_not_listed(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.write("other.toml", "other = true\n")
    git_repo.commit_all("add toml files", "Base Author", "base@example.com")
    git_repo.fetch_origin()

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"changed\"\n")
    git_repo.commit_all("edit one toml", "Feature Author", "feature@example.com")
    git_repo.fetch_origin()

    changed = notifier.get_changed_files(["toml"], "development", "feature/xyz")

    assert changed == ["app.toml"]
