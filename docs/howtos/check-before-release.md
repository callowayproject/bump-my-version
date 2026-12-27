# How to check the version before a release

`bump-my-version check` verifies, without changing anything, that every configured file contains the current version as the last bump would have left it. A file that somebody forgot to bump, or bumped by hand to a different version, makes the check fail with a non-zero exit status.

```console
$ bump-my-version check
Version 1.2.3 is consistent across the checked files.
```

```console
$ bump-my-version check
Did not find '1.2.3' in file: 'CITATION.cff'
```

A file configuration whose `search` contains the current version is searched exactly as the next `bump` would search it. A `search` without the version, like an `## Unreleased` changelog heading, is consumed by the bump, so its `replace` is looked for instead, rendered with the current version. Other fields in it, like the date of the bump, match anything, as do back-references (ex. `\g<0>`) in a regex `replace`. With

```toml title=".bumpversion.toml or other config file"
[[tool.bumpversion.files]]
filename = "CHANGELOG.md"
search = "## Unreleased"
replace = "## {new_version} ({now:%Y-%m-%d})"
```

the `CHANGELOG.md` must contain a `## 1.2.3 (…)` heading, so a release whose changelog was not bumped fails the check.

A file that cannot be checked is named in a warning, and does not fail the check: a missing file with `ignore_missing_file`, or a configuration with the version in neither `search` nor `replace`.

`check` does not know which part was bumped last. A file that `bump` skips for some part, because of [`include_bumps`](../reference/configuration/file.md#include_bumps) or [`exclude_bumps`](../reference/configuration/file.md#exclude_bumps), is therefore only named in the warning when it lacks the version. It still must exist.

The PEP 621 `project.version` in `pyproject.toml`, which `bump` keeps in sync with `current_version`, is checked too.

## Block a release in CI/CD

When the release is triggered by pushing a tag, pass the tag with `--release-tag`. The check then also fails unless the tag matches [`tag_name`](../reference/configuration/global.md#tag_name) rendered with the current version, as `bump --tag` would create it:

```yaml title=".github/workflows/release.yml"
on:
  push:
    tags: ["v*"]

jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: pipx run bump-my-version check --release-tag "$GITHUB_REF_NAME"
      # build and publish
```

## Tag a release whose files were bumped by hand

If you bump the files yourself, or with `bump-my-version bump --no-commit --no-tag` and then commit them together with other changes, run the check before tagging:

```bash
bump-my-version check && git tag "v$(bump-my-version show current_version)"
```

If the version comes from the tag (ex. with `hatch-vcs`), check the files against it with `--current-version` instead of the configured one:

```bash
bump-my-version check --current-version "${GITHUB_REF_NAME#v}"
```

## Require more than the version

The check uses each file's own [`search`](../reference/configuration/file.md#search). A file configuration whose `replace` puts back what it found (`\g<0>`) is never changed by `bump`, but its pattern must still be present. For example, to require a dated changelog heading for the current version:

```toml title=".bumpversion.toml or other config file"
[[tool.bumpversion.files]]
filename = "CHANGELOG.md"
search = "^## {current_version} \\(\\d{{4}}-\\d{{2}}-\\d{{2}}\\)"
replace = "\\g<0>"
regex = true
```
