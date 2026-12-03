# Changelog fragments

Add your PR's changelog entry here as its own file instead of editing
`CHANGELOG.md`, so PRs don't conflict with each other.

- Name it `<issue>.<section>.md`, for example `571.fixed.md`. The section is one
  of `added`, `changed`, `deprecated`, `removed`, `fixed` or `security`.
- One file holds one entry. A second entry for the same issue in the same section
  goes in `571.fixed.2.md`. Each fragment counts toward the PR's 8-file limit.
- Write only the entry: no `###` heading, since the file name sets the section.
- Write the entry as it would appear under `[Unreleased]`, with its link
  references below it:

  ```markdown
  - **`tycoon doctor` names the directory it can't write** ([#571][]). ...

  [#571]: https://github.com/Database-Tycoon/tycoon-cli/issues/571
  ```

`uv run python scripts/assemble_changelog.py --check` validates the names.
At release time a maintainer runs the script without `--check` to move every
fragment into `CHANGELOG.md` and delete it. The script ignores this README.
