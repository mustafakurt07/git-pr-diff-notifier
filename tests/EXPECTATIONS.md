# Test expectation notes

Issue #002 kept the existing regression assertions for normal Git and email behavior.

No existing test needed a changed expected value. The previous suite already expected safe public results for invalid refs:

- unknown commits still return `Diff failed`
- missing origin branches still return `[]` or `Error occurred`
- invalid blame lines still return `Unknown`

The following observable details changed for security reasons and are covered by the new tests:

- Git stderr and command lines are no longer printed. Callers still receive the same return values.
- Shell metacharacters in refs are treated as invalid Git input instead of being interpolated into a shell command.
- Filenames with spaces, quotes, globs, leading dashes, or command substitutions are processed as literal paths.
- `git diff --name-only` now uses NUL-separated output so quoted special filenames are preserved. Normal filenames keep the same public results.
