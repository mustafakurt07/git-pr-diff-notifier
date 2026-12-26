def test_added_line_uses_blame_author_from_working_tree(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"demo\"\nowner = \"feature\"\n")
    git_repo.commit_all("add owner", "Feature Author", "feature@example.com")

    assert notifier.get_author("app.toml", 1) == "Base Author"
    assert notifier.get_author("app.toml", 2) == "Feature Author"


def test_changed_lines_embed_blame_author_for_additions(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"demo\"\nowner = \"feature\"\n")
    commit = git_repo.commit_all("add owner", "Feature Author", "feature@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert changes.lines[0].author == "Feature Author"
    assert all(line.author != "Base Author" for line in changes.lines)


def test_deleted_line_author_comes_from_current_tree_line(git_repo, notifier):
    git_repo.write("notes.toml", "alpha\nbravo\ncharlie\n")
    git_repo.commit_all("add three lines", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("notes.toml", "alpha\ncharlie\n")
    commit = git_repo.commit_all("delete bravo", "Deleter Author", "deleter@example.com")

    changes = notifier.get_changed_lines("notes.toml", "development", commit)

    assert changes.lines[0].kind == "deleted"
    assert changes.lines[0].line_number == 2
    assert changes.lines[0].author == "Base Author"
    assert all(line.author != "Deleter Author" for line in changes.lines)
    assert notifier.get_author("notes.toml", 2) == "Base Author"


def test_missing_file_returns_unknown_author(git_repo, notifier):
    assert notifier.get_author("missing.toml", 1) == "Unknown"


def test_invalid_line_number_returns_unknown_author(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    assert notifier.get_author("app.toml", 0) == "Unknown"
    assert notifier.get_author("app.toml", 99) == "Unknown"


def test_later_commit_on_same_line_updates_blame_author(git_repo, notifier):
    git_repo.write("app.toml", "name = \"demo\"\n")
    git_repo.commit_all("add toml", "Base Author", "base@example.com")

    git_repo.start_branch("feature/xyz")
    git_repo.write("app.toml", "name = \"first\"\n")
    git_repo.commit_all("first edit", "First Author", "first@example.com")
    git_repo.write("app.toml", "name = \"second\"\n")
    commit = git_repo.commit_all("second edit", "Second Author", "second@example.com")

    changes = notifier.get_changed_lines("app.toml", "development", commit)

    assert notifier.get_author("app.toml", 1) == "Second Author"
    assert any(line.author == "Second Author" for line in changes.lines)
    assert all(line.author != "First Author" for line in changes.lines)
