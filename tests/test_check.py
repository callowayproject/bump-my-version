"""Tests for the bumpversion.check module."""

from pathlib import Path
from textwrap import dedent

import pytest

from bumpversion.check import do_check
from bumpversion.config import get_configuration
from tests.conftest import inside_dir


def write_config(path: Path, body: str = "", current_version: str = "1.2.3", name: str = ".bumpversion.toml") -> Path:
    """Write a minimal configuration file with the given extra TOML."""
    config_file = path / name
    config_file.write_text(
        dedent(f"""
        [tool.bumpversion]
        current_version = "{current_version}"
        """)
        + dedent(body),
        encoding="utf-8",
    )
    return config_file


class TestDoCheck:
    """Tests for the do_check function."""

    def test_consistent_files_report_no_problems(self, tmp_path: Path) -> None:
        """Every configured file containing the current version is consistent."""
        # Arrange
        (tmp_path / "VERSION").write_text("1.2.3\n")
        (tmp_path / "setup.py").write_text("version = '1.2.3'\n")
        config_file = write_config(
            tmp_path,
            '[[tool.bumpversion.files]]\nfilename = "VERSION"\n[[tool.bumpversion.files]]\nfilename = "setup.py"\n',
        )

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert problems == []

    def test_does_not_modify_files(self, tmp_path: Path) -> None:
        """Checking leaves the files untouched."""
        # Arrange
        (tmp_path / "VERSION").write_text("1.2.3\n")
        config_file = write_config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "VERSION"\n')
        before = config_file.read_text()

        # Act
        with inside_dir(tmp_path):
            do_check(get_configuration(config_file))

        # Assert
        assert (tmp_path / "VERSION").read_text() == "1.2.3\n"
        assert config_file.read_text() == before

    def test_reports_every_file_without_the_version(self, tmp_path: Path) -> None:
        """All the files with a stale version are reported, not just the first one."""
        # Arrange
        (tmp_path / "VERSION").write_text("1.2.2\n")
        (tmp_path / "setup.py").write_text("version = '1.2.1'\n")
        (tmp_path / "README.md").write_text("Version 1.2.3\n")
        config_file = write_config(
            tmp_path,
            '[[tool.bumpversion.files]]\nfilename = "VERSION"\n'
            '[[tool.bumpversion.files]]\nfilename = "setup.py"\n'
            '[[tool.bumpversion.files]]\nfilename = "README.md"\n',
        )

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == 2
        assert "VERSION" in problems[0]
        assert "setup.py" in problems[1]

    @pytest.mark.parametrize(
        ("changelog", "problem_count"),
        [
            pytest.param("## 1.2.3 (unreleased)\n", 1, id="undated-heading-fails"),
            pytest.param("## 1.2.3 (2026-10-05)\n", 0, id="dated-heading-passes"),
        ],
    )
    def test_uses_the_configured_search_pattern(self, tmp_path: Path, changelog: str, problem_count: int) -> None:
        """A file is searched with its own `search`, so ex. a dated changelog heading can be required."""
        # Arrange
        (tmp_path / "CHANGELOG.md").write_text(changelog)
        config_file = write_config(
            tmp_path,
            """
            [[tool.bumpversion.files]]
            filename = "CHANGELOG.md"
            search = "^## {current_version} \\\\(\\\\d{{4}}-\\\\d{{2}}-\\\\d{{2}}\\\\)"
            regex = true
            """,
        )

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == problem_count
        assert all("CHANGELOG.md" in problem for problem in problems)

    def test_respects_ignore_missing_version(self, tmp_path: Path) -> None:
        """A file allowed to miss the version is not a problem."""
        # Arrange
        (tmp_path / "VERSION").write_text("nothing here\n")
        config_file = write_config(
            tmp_path, '[[tool.bumpversion.files]]\nfilename = "VERSION"\nignore_missing_version = true\n'
        )

        # Act
        with inside_dir(tmp_path):
            result = do_check(get_configuration(config_file))

        # Assert
        assert result.problems == []
        assert result.unchecked_files == ["VERSION"]

    def test_missing_file_is_a_problem(self, tmp_path: Path) -> None:
        """A configured file that does not exist is a problem."""
        # Arrange
        config_file = write_config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "VERSION"\n')

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == 1
        assert "VERSION" in problems[0]

    def test_ignored_missing_file_is_unchecked(self, tmp_path: Path) -> None:
        """A file allowed to be missing is not a problem, but is reported as unchecked."""
        # Arrange
        config_file = write_config(
            tmp_path, '[[tool.bumpversion.files]]\nfilename = "VERSION"\nignore_missing_file = true\n'
        )

        # Act
        with inside_dir(tmp_path):
            result = do_check(get_configuration(config_file))

        # Assert
        assert result.problems == []
        assert result.unchecked_files == ["VERSION"]

    @pytest.mark.parametrize(
        ("bump_filter", "problem_count"),
        [
            pytest.param("", 1, id="unfiltered"),
            pytest.param('include_bumps = ["major", "minor", "patch"]', 1, id="every-part-included"),
            pytest.param('exclude_bumps = ["patch"]', 0, id="some-part-excluded"),
        ],
    )
    def test_only_files_skipped_by_a_bump_may_be_stale(
        self, tmp_path: Path, bump_filter: str, problem_count: int
    ) -> None:
        """A stale file is a problem unless `bump` would skip it for some version part."""
        # Arrange
        (tmp_path / "VERSION").write_text("1.2.2\n")
        config_file = write_config(
            tmp_path, f'[[tool.bumpversion.files]]\nfilename = "VERSION"\n{bump_filter}\n'
        )

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == problem_count

    def test_missing_filtered_file_is_a_problem(self, tmp_path: Path) -> None:
        """Bump filters excuse a stale version, not a missing file."""
        # Arrange
        config_file = write_config(
            tmp_path, '[[tool.bumpversion.files]]\nfilename = "VERSION"\nexclude_bumps = ["patch"]\n'
        )

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == 1

    def test_reports_stale_pep621_version(self, tmp_path: Path) -> None:
        """The PEP 621 `project.version`, which bump keeps in sync, must match too."""
        # Arrange
        config_file = write_config(tmp_path, name="pyproject.toml")
        config_file.write_text('[project]\nname = "x"\nversion = "1.2.2"\n' + config_file.read_text())

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == 1
        assert "1.2.2" in problems[0]

    def test_release_tag_must_match_tag_name(self, tmp_path: Path) -> None:
        """The release tag is compared with `tag_name` rendered with the current version."""
        # Arrange
        config_file = write_config(tmp_path)

        # Act
        with inside_dir(tmp_path):
            config = get_configuration(config_file)
            matching = do_check(config, "v1.2.3").problems
            mismatching = do_check(config, "v1.2.4").problems

        # Assert
        assert matching == []
        assert len(mismatching) == 1
        assert "'v1.2.4'" in mismatching[0]
        assert "'v1.2.3'" in mismatching[0]

    def test_release_tag_uses_custom_tag_name(self, tmp_path: Path) -> None:
        """A custom `tag_name` is honored."""
        # Arrange
        config_file = write_config(tmp_path, 'tag_name = "release-{new_version}"\n')

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file), "release-1.2.3").problems

        # Assert
        assert problems == []

    def test_release_tag_renders_version_components(self, tmp_path: Path) -> None:
        """A `tag_name` made of version components and a custom serialization is rendered as `bump --tag` would."""
        # Arrange
        config_file = write_config(
            tmp_path,
            """
            tag_name = "release/{new_major}.{new_minor}"
            serialize = ["{major}.{minor}.{patch}"]
            """,
        )

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file), "release/1.2").problems

        # Assert
        assert problems == []


class TestVersionLessSearch:
    """A `search` without the current version is consumed by the bump, so the rendered `replace` is required."""

    CHANGELOG = """
        [[tool.bumpversion.files]]
        filename = "CHANGELOG.md"
        search = "## Unreleased"
        replace = "## {new_version} ({now:%Y-%m-%d})"
        """

    def test_unbumped_changelog_is_reported(self, tmp_path: Path) -> None:
        """A changelog still holding `## Unreleased` instead of the current version is a problem."""
        # Arrange
        (tmp_path / "CHANGELOG.md").write_text("## Unreleased\n- fix\n\n## 1.2.2 (2026-09-01)\n")
        config_file = write_config(tmp_path, self.CHANGELOG)

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert len(problems) == 1
        assert "CHANGELOG.md" in problems[0]

    def test_bumped_changelog_passes_whatever_the_date(self, tmp_path: Path) -> None:
        """Fields other than the version, like the date of the bump, match anything."""
        # Arrange
        (tmp_path / "CHANGELOG.md").write_text("## Unreleased\n\n## 1.2.3 (2020-01-31)\n- fix\n")
        config_file = write_config(tmp_path, self.CHANGELOG)

        # Act
        with inside_dir(tmp_path):
            result = do_check(get_configuration(config_file))

        # Assert
        assert result.problems == []
        assert result.unchecked_files == []

    def test_replace_pattern_is_readable_in_the_problem(self, tmp_path: Path) -> None:
        """The problem shows the `replace` with the version rendered, not the escaped regular expression."""
        # Arrange
        (tmp_path / "CHANGELOG.md").write_text("## Unreleased\n")
        config_file = write_config(tmp_path, self.CHANGELOG)

        # Act
        with inside_dir(tmp_path):
            problems = do_check(get_configuration(config_file)).problems

        # Assert
        assert problems[0].startswith("Did not find '## 1.2.3 ({now:%Y-%m-%d})' in file:")

    def test_patterns_without_any_version_cannot_be_checked(self, tmp_path: Path) -> None:
        """Neither `search` nor `replace` holding the version leaves the file unchecked."""
        # Arrange
        (tmp_path / "CHANGELOG.md").write_text("## Unreleased\n")
        config_file = write_config(
            tmp_path,
            """
            [[tool.bumpversion.files]]
            filename = "CHANGELOG.md"
            search = "## Unreleased"
            replace = "## Released"

            [[tool.bumpversion.files]]
            filename = "CHANGELOG.md"
            search = "^## Unreleased"
            replace = "\\\\g<0> released"
            regex = true
            """,
        )

        # Act
        with inside_dir(tmp_path):
            result = do_check(get_configuration(config_file))

        # Assert
        assert result.problems == []
        assert result.unchecked_files == ["CHANGELOG.md", "CHANGELOG.md"]
