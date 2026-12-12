"""Tests for the bump module."""

import shutil
from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock, patch

import pytest
import tomlkit
from click.testing import CliRunner, Result

from bumpversion import bump, cli
from bumpversion.config import get_configuration
from bumpversion.exceptions import BadInputError, ConfigurationError, VersionNotFoundError
from bumpversion.files import ConfiguredFile
from bumpversion.scm.git import Git
from bumpversion.scm.models import SCMConfig, SCMInfo
from bumpversion.utils import run_command
from tests.conftest import get_config_data, inside_dir


@pytest.fixture
def mock_context():
    """A mock context for testing."""
    return {"current_version": "1.2.3", "new_version": "1.2.4"}


class TestGetNextVersion:
    """Tests for the get_next_version function."""

    def test_passing_a_new_version_should_override_a_version_part(self, tmp_path: Path):
        """Passing a new version should return that version, even if a version part is provided."""
        # Arrange
        with inside_dir(tmp_path):
            conf, version_config, current_version = get_config_data({"current_version": "0.1.0"})
            version_part = "patch"
            new_version = "1.2.3"
            expected_next_version = version_config.parse("1.2.3")

            # Act
            actual_next_version = bump.get_next_version(current_version, conf, version_part, new_version)

        # Assert
        assert actual_next_version == expected_next_version

    def test_passing_version_part_should_increment_part(self):
        """If a version part is provided, it should return the increment of that part."""
        # Arrange
        conf, version_config, current_version = get_config_data({"current_version": "0.1.0"})
        version_part = "major"
        new_version = None
        expected_next_version = version_config.parse("1.0.0")

        # Act
        actual_next_version = bump.get_next_version(current_version, conf, version_part, new_version)

        # Assert
        assert actual_next_version == expected_next_version

    def test_passing_no_arguments_raises_error(self):
        """If no arguments are provided, an error should be raised."""
        # Arrange
        current_version = MagicMock()
        conf = MagicMock()
        version_part = None
        new_version = None

        # Act/Assert
        with pytest.raises(ConfigurationError):
            bump.get_next_version(current_version, conf, version_part, new_version)

    @pytest.mark.parametrize(
        ["version_part", "to_value"],
        [
            pytest.param("pre_l", None, id="increment-past-last-value"),
            pytest.param("pre_l", "zzz", id="to-value-not-in-values"),
            pytest.param("patch", "abc", id="to-value-not-numeric"),
        ],
    )
    def test_invalid_part_value_raises_bad_input_error(self, version_part: str, to_value):
        """A part that can't take its next value raises a BumpVersionError, so the CLI reports it cleanly."""
        conf, _, current_version = get_config_data(
            {
                "current_version": "1.0.0",
                "parse": r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)((?P<pre_l>a|b|rc)(?P<pre_n>\d+))?",
                "serialize": ["{major}.{minor}.{patch}{pre_l}{pre_n}", "{major}.{minor}.{patch}"],
                "parts": {"pre_l": {"values": ["a", "b", "rc", "final"], "optional_value": "final"}},
            }
        )

        with pytest.raises(BadInputError) as exc_info:
            bump.get_next_version(current_version, conf, version_part, None, to_value)

        assert isinstance(exc_info.value.__cause__, ValueError)
        assert exc_info.value.message == str(exc_info.value.__cause__)


class TestDoBump:
    """Tests for the do_bump function."""

    @patch("bumpversion.files.modify_files")
    @patch("bumpversion.bump.update_config_file")
    def test_passing_version_part_increments_part(
        self, mock_update_config_file, mock_modify_files, scm_config: SCMConfig
    ):
        """If a version part is provided, and no new version, it should increment that part."""
        # Arrange
        version_part = "major"
        new_version = None
        conf, _, current_version = get_config_data(
            {
                "current_version": "1.2.3",
                "files": [{"filename": "foo.txt"}, {"filename": "bar.txt"}],
            }
        )
        conf.scm_info = SCMInfo(scm_config)
        dry_run = False

        # Act
        bump.do_bump(version_part, new_version, conf, dry_run=dry_run)

        # Assert
        mock_modify_files.assert_called_once()
        mock_update_config_file.assert_called_once()
        assert {f.file_change.filename for f in mock_modify_files.call_args[0][0]} == {
            "foo.txt",
            "bar.txt",
        }
        assert mock_update_config_file.call_args[0][0] is None
        assert mock_update_config_file.call_args[0][1] == conf
        assert mock_update_config_file.call_args[0][2] == current_version
        assert mock_update_config_file.call_args[0][3] == current_version.bump(version_part)
        assert mock_update_config_file.call_args[0][5] is False

    @patch("bumpversion.files.modify_files")
    @patch("bumpversion.bump.update_config_file")
    def test_passing_new_version_sets_version(self, mock_update_config_file, mock_modify_files, scm_config: SCMConfig):
        """If a new version is provided, it should set the version to that new version."""
        # Arrange
        version_part = None
        new_version = "2.0.0"
        conf, version_config, current_version = get_config_data(
            {
                "current_version": "1.2.3",
            }
        )
        conf.scm_info = SCMInfo(scm_config)
        dry_run = True

        # Act
        bump.do_bump(version_part, new_version, conf, dry_run=dry_run)

        # Assert
        mock_modify_files.assert_called_once()
        assert mock_modify_files.call_args[0][0] == []
        assert mock_modify_files.call_args[0][1] == current_version
        assert mock_modify_files.call_args[0][2] == version_config.parse(new_version)

        mock_update_config_file.assert_called_once()
        assert mock_update_config_file.call_args[0][0] is None
        assert mock_update_config_file.call_args[0][1] == conf
        assert mock_update_config_file.call_args[0][2] == current_version
        assert mock_update_config_file.call_args[0][3] == version_config.parse(new_version)
        assert mock_update_config_file.call_args[0][5] is dry_run

    @patch("bumpversion.bump.commit_and_tag")
    @patch("bumpversion.bump.update_config_file")
    def test_doesnt_commit_if_modify_error(
        self, mock_update_config_file, mock_commit_and_tag, tmp_path: Path, fixtures_path: Path
    ):
        """If there is an error modifying a file, the commit should not happen."""
        # Arrange
        setup_py_path = tmp_path / "setup.py"
        setup_py_path.touch()
        init_path = tmp_path / "bumpversion/__init__.py"
        init_path.parent.mkdir(parents=True)
        init_path.touch()
        orig_config_path = fixtures_path / "basic_cfg.toml"
        dest_config_path = tmp_path / "pyproject.toml"
        shutil.copyfile(orig_config_path, dest_config_path)
        version_part = "patch"

        # Act
        with inside_dir(tmp_path):
            conf = get_configuration(config_file=dest_config_path)
            with pytest.raises(VersionNotFoundError):
                bump.do_bump(version_part, None, conf)

        # Assert
        mock_commit_and_tag.assert_not_called()

        mock_update_config_file.assert_not_called()

    def test_modify_error_leaves_files_and_config_current_version_untouched(self, tmp_path: Path):
        """If a file cannot be changed, no file and not the config's current_version is changed."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("1.2.3", encoding="utf-8")
        changelog_path = tmp_path / "CHANGELOG.md"
        changelog_path.write_text("# 1.2.3\n", encoding="utf-8")
        config_path = tmp_path / ".bumpversion.toml"
        config_content = dedent(
            """\
            [tool.bumpversion]
            current_version = "1.2.3"

            [[tool.bumpversion.files]]
            filename = "VERSION"

            [[tool.bumpversion.files]]
            filename = "CHANGELOG.md"
            search = "# Unreleased"
            replace = "# {new_version}"
            """
        )
        config_path.write_text(config_content, encoding="utf-8")

        # Act
        with inside_dir(tmp_path):
            conf = get_configuration(config_file=config_path)
            with pytest.raises(VersionNotFoundError):
                bump.do_bump("patch", None, conf, config_path)

        # Assert
        assert version_path.read_text() == "1.2.3"
        assert changelog_path.read_text() == "# 1.2.3\n"
        assert config_path.read_text() == config_content

    @patch("bumpversion.files.modify_files")
    @patch("bumpversion.bump.update_config_file")
    def test_when_new_equals_current_nothing_happens(self, mock_update_config_file, mock_modify_files, tmp_path: Path):
        """When the new version is the same as the current version, nothing should happen."""
        # Arrange
        version_part = None
        new_version = "1.2.3"

        with inside_dir(tmp_path):
            conf, _, _ = get_config_data({"current_version": "1.2.3"})
            # Act
            bump.do_bump(version_part, new_version, conf)

        # Assert
        mock_modify_files.assert_not_called()
        mock_update_config_file.assert_not_called()

    def test_passing_no_arguments_raises_error(self, scm_config: SCMConfig):
        """If no arguments are provided, an error should be raised."""
        # Arrange
        version_part = None
        new_version = None
        conf, _, _ = get_config_data({"current_version": "1.2.3"})
        conf.scm_info = SCMInfo(scm_config)
        dry_run = False

        # Act/Assert
        with pytest.raises(ConfigurationError):
            bump.do_bump(version_part, new_version, conf, dry_run=dry_run)

    @patch("bumpversion.files.modify_files")
    @patch("bumpversion.bump.update_config_file")
    def test_includes_files_with_include_bumps(
        self, mock_update_config_file, mock_modify_files, scm_config: SCMConfig
    ):
        """Files that have include_bumps are included when those bumps happen."""
        # Arrange
        new_version = None
        conf, _, _ = get_config_data(
            {
                "current_version": "1.2.3",
                "files": [{"filename": "foo.txt", "include_bumps": ["major", "minor"]}, {"filename": "bar.txt"}],
            }
        )
        conf.scm_info = SCMInfo(scm_config)
        dry_run = False

        # Act
        bump.do_bump("patch", new_version, conf, dry_run=dry_run)

        # Assert
        assert {f.file_change.filename for f in mock_modify_files.call_args[0][0]} == {"bar.txt"}

        # Act
        bump.do_bump("minor", new_version, conf, dry_run=dry_run)

        # Assert
        assert {f.file_change.filename for f in mock_modify_files.call_args[0][0]} == {"foo.txt", "bar.txt"}

    @patch("bumpversion.files.modify_files")
    @patch("bumpversion.bump.update_config_file")
    def test_excludes_files_with_exclude_bumps(
        self, mock_update_config_file, mock_modify_files, scm_config: SCMConfig
    ):
        """Files that have exclude_bumps are excluded when those bumps happen."""
        # Arrange
        new_version = None
        conf, _, _ = get_config_data(
            {
                "current_version": "1.2.3",
                "files": [{"filename": "foo.txt", "exclude_bumps": ["patch"]}, {"filename": "bar.txt"}],
            }
        )
        conf.scm_info = SCMInfo(scm_config)
        dry_run = False

        # Act
        bump.do_bump("patch", new_version, conf, dry_run=dry_run)

        # Assert
        assert {f.file_change.filename for f in mock_modify_files.call_args[0][0]} == {"bar.txt"}

        # Act
        bump.do_bump("minor", new_version, conf, dry_run=dry_run)

        # Assert
        assert {f.file_change.filename for f in mock_modify_files.call_args[0][0]} == {"foo.txt", "bar.txt"}


class TestCommitAndTag:
    """Tests for the commit_and_tag function."""

    def test_does_nothing_if_no_scm_tool(self, scm_config: SCMConfig):
        """If there is no SCM tool, nothing should happen."""
        # Arrange
        conf, _, _ = get_config_data(
            {
                "current_version": "1.2.3",
            }
        )
        conf.scm_info = SCMInfo(scm_config)
        conf.scm_info.tool = None
        mock_commit_and_tag = MagicMock()
        conf.scm_info.commit_and_tag = mock_commit_and_tag
        mock_context = MagicMock()

        # Act
        bump.commit_and_tag(conf, None, [], mock_context, False)

        # Assert
        assert mock_commit_and_tag.call_count == 0

    def test_calls_scm_tool_commit_and_tag_with_files(self, mock_context, scm_config: SCMConfig):
        """When there is an SCM tool, the files should be passed to the SCM tool."""
        # Arrange
        conf, version_config, _ = get_config_data(
            {"current_version": "1.2.3", "files": [{"filename": "foo.txt"}, {"filename": "bar.txt"}]}
        )
        conf.scm_info = MagicMock(spec=SCMInfo)
        conf.scm_info.tool = MagicMock(spec=Git)
        configured_files = [ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

        # Act
        bump.commit_and_tag(conf, None, configured_files, mock_context, False)

        # Assert
        conf.scm_info.commit_and_tag.assert_called_once()
        assert set(conf.scm_info.commit_and_tag.call_args[0][0]) == {"foo.txt", "bar.txt"}

    def test_includes_config_file_in_files(self, mock_context, scm_config: SCMConfig):
        """If the config file is passed to commit_and_tag, it should be included in the files list."""
        # Arrange
        config, version_config, _ = get_config_data(
            {"current_version": "1.2.3", "files": [{"filename": "foo.txt"}, {"filename": "bar.txt"}]}
        )
        config.scm_info = MagicMock(spec=SCMInfo)
        config.scm_info.tool = MagicMock(spec=Git)
        configured_files = [ConfiguredFile(file_cfg, version_config) for file_cfg in config.files]

        # Act
        bump.commit_and_tag(config, Path("pyproject.toml"), configured_files, mock_context, False)

        # Assert
        config.scm_info.commit_and_tag.assert_called_once()
        assert set(config.scm_info.commit_and_tag.call_args[0][0]) == {"foo.txt", "bar.txt", "pyproject.toml"}


def test_key_path_required_for_toml_change(tmp_path: Path, caplog):
    """If the key_path is not provided, the toml file should use standard search and replace."""
    # Arrange
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        dedent(
            """
            [project]
            version = "0.1.26"

            [tool.bumpversion]
            current_version = "0.1.26"
            allow_dirty = true
            commit = true

            [[tool.bumpversion.files]]
            filename = "pyproject.toml"
            search = "version = \\"{current_version}\\""
            replace = "version = \\"{new_version}\\""

            [tool.othertool]
            bake_cookies = true
            ignore-words-list = "sugar, salt, flour"
            """
        ),
        encoding="utf-8",
    )

    # Act
    runner: CliRunner = CliRunner()
    with inside_dir(tmp_path):
        result: Result = runner.invoke(
            cli.cli,
            ["bump", "-vv", "minor"],
        )

    if result.exit_code != 0:
        print(caplog.text)
        print("Here is the output:")
        print(result.output)
        import traceback

        print(traceback.print_exception(result.exc_info[1]))

    # Assert
    assert result.exit_code == 0
    assert config_path.read_text() == dedent(
        """
        [project]
        version = "0.2.0"

        [tool.bumpversion]
        current_version = "0.2.0"
        allow_dirty = true
        commit = true

        [[tool.bumpversion.files]]
        filename = "pyproject.toml"
        search = "version = \\"{current_version}\\""
        replace = "version = \\"{new_version}\\""

        [tool.othertool]
        bake_cookies = true
        ignore-words-list = "sugar, salt, flour"
        """
    )


class TestPep621Fallback:
    """Tests around the PEP-621 fallback mechanism."""

    def test_uses_static_pep261_when_missing_current_version(self, tmp_path: Path, caplog):
        """If tool.bumpversion.current_version is not defined, but static project.version is, use that."""
        # Arrange
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            dedent(
                """
                [project]
                version = "0.1.26"

                [tool.bumpversion]
                allow_dirty = true
                commit = true

                [tool.othertool]
                bake_cookies = true
                ignore-words-list = "sugar, salt, flour"

                [tool.other-othertool]
                version = "0.1.26"
                """
            ),
            encoding="utf-8",
        )

        # Act
        runner: CliRunner = CliRunner()
        with inside_dir(tmp_path):
            result: Result = runner.invoke(
                cli.cli,
                ["bump", "-vv", "minor"],
            )

        if result.exit_code != 0:
            print(caplog.text)
            print("Here is the output:")
            print(result.output)
            import traceback

            print(traceback.print_exception(result.exc_info[1]))

        # Assert
        assert result.exit_code == 0
        assert config_path.read_text() == dedent(
            """
            [project]
            version = "0.2.0"

            [tool.bumpversion]
            allow_dirty = true
            commit = true

            [tool.othertool]
            bake_cookies = true
            ignore-words-list = "sugar, salt, flour"

            [tool.other-othertool]
            version = "0.1.26"
            """
        )

    def test_does_not_use_dynamic_pep621(self, tmp_path: Path, caplog):
        """
        If tool.bumpversion.current_version is not defined and dynamic project.version is, raise an error.

        A dynamic pep621 version is ignored, so when current_version is also missing, it should raise a
        ConfigurationError because it can't determine the current version.
        """
        from bumpversion.exceptions import ConfigurationError

        # Arrange
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            dedent(
                """
                [project]
                dynamic = ["version"]

                [tool.bumpversion]
                allow_dirty = true
                commit = true

                [tool.othertool]
                bake_cookies = true
                ignore-words-list = "sugar, salt, flour"

                [tool.other-othertool]
                version = "0.1.26"
                """
            ),
            encoding="utf-8",
        )

        with inside_dir(tmp_path):
            with pytest.raises(ConfigurationError):
                get_configuration(config_file=config_path)

    def test_static_pep621_value_always_updated(self, tmp_path: Path, caplog):
        """Always update project.version if it is static."""
        # Arrange
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            dedent(
                """
                [project]
                version = "0.1.26"

                [tool.bumpversion]
                current_version = "0.1.26"
                allow_dirty = true
                commit = true

                [tool.othertool]
                bake_cookies = true
                ignore-words-list = "sugar, salt, flour"

                [tool.other-othertool]
                version = "0.1.26"
                """
            ),
            encoding="utf-8",
        )

        # Act
        runner: CliRunner = CliRunner()
        with inside_dir(tmp_path):
            result: Result = runner.invoke(
                cli.cli,
                ["bump", "-vv", "minor"],
            )

        if result.exit_code != 0:
            print(caplog.text)
            print("Here is the output:")
            print(result.output)
            import traceback

            print(traceback.print_exception(result.exc_info[1]))

        # Assert
        assert result.exit_code == 0
        assert config_path.read_text() == dedent(
            """
            [project]
            version = "0.2.0"

            [tool.bumpversion]
            current_version = "0.2.0"
            allow_dirty = true
            commit = true

            [tool.othertool]
            bake_cookies = true
            ignore-words-list = "sugar, salt, flour"

            [tool.other-othertool]
            version = "0.1.26"
            """
        )

    def test_pyproject_in_files_new_version_starting_with_old(self, tmp_path: Path):
        """A pyproject.toml files entry and a new version that starts with the old one (1.2 -> 1.2.1)."""
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            dedent(
                """
                [project]
                version = "1.2"

                [tool.bumpversion]
                current_version = "1.2"
                parse = "(?P<major>\\\\d+)\\\\.(?P<minor>\\\\d+)(\\\\.(?P<patch>\\\\d+))?"
                serialize = ["{major}.{minor}.{patch}", "{major}.{minor}"]
                allow_dirty = true

                [[tool.bumpversion.files]]
                filename = "pyproject.toml"
                search = 'version = "{current_version}"'
                replace = 'version = "{new_version}"'
                """
            ),
            encoding="utf-8",
        )

        with inside_dir(tmp_path):
            result: Result = CliRunner().invoke(cli.cli, ["bump", "patch"])

        assert result.exit_code == 0, result.output
        contents = config_path.read_text()
        assert 'version = "1.2.1"' in contents
        assert 'current_version = "1.2.1"' in contents
        assert "1.2.1.1" not in contents

    @pytest.mark.parametrize("regex", [False, True])
    def test_pyproject_already_updated_with_regex_replace(self, tmp_path: Path, regex: bool):
        """A replacement holding a regex backreference still recognizes an already updated value."""
        global_pattern = "regex = true\nsearch = \x27(){current_version}\x27\nreplace = \x27\\g<1>{new_version}\x27"
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            "[project]\nversion = \"1.2\"\n[tool.bumpversion]\ncurrent_version = \"1.2\"\n"
            "parse = \x27(?P<major>\\d+)\\.(?P<minor>\\d+)(\\.(?P<patch>\\d+))?\x27\n"
            'serialize = ["{major}.{minor}.{patch}", "{major}.{minor}"]\nallow_dirty = true\n'
            + (f"{global_pattern}\n" if regex else "")
            + '[[tool.bumpversion.files]]\nfilename = "pyproject.toml"\nregex = false\n'
            + 'search = \'version = "{current_version}"\'\nreplace = \'version = "{new_version}"\'\n',
            encoding="utf-8",
        )

        with inside_dir(tmp_path):
            result: Result = CliRunner().invoke(cli.cli, ["bump", "patch"])

        assert result.exit_code == 0, result.output
        contents = config_path.read_text()
        assert contents.count('version = "1.2.1"') == 2
        assert "1.2.1.1" not in contents

    def test_mismatched_pep621_value_not_updated(self, tmp_path: Path, caplog):
        """A project.version that only starts with the current version is left alone, with a warning."""
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            '[project]\nversion = "0.1.26.5"\n[tool.bumpversion]\ncurrent_version = "0.1.26"\nallow_dirty = true\n',
            encoding="utf-8",
        )

        with inside_dir(tmp_path):
            result: Result = CliRunner().invoke(cli.cli, ["bump", "minor"])

        assert result.exit_code == 0, result.output
        contents = config_path.read_text()
        assert 'version = "0.1.26.5"' in contents
        assert 'current_version = "0.2.0"' in contents
        assert "Not updating project.version" in caplog.text

    def test_pep621_updated_when_serialization_uses_environment(self, tmp_path: Path, monkeypatch):
        """project.version is updated when the serialized version changes between runs via env variables."""
        monkeypatch.setenv("BUILD_NUMBER", "568")
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            '[project]\nversion = "1.2.3.dev1+b567"\n[tool.bumpversion]\ncurrent_version = "1.2.3.dev1+b567"\n'
            "parse = '(?P<major>\\d+)\\.(?P<minor>\\d+)\\.(?P<patch>\\d+)\\.dev(?P<pre_n>\\d+)'\n"
            'serialize = ["{major}.{minor}.{patch}.dev{pre_n}+b{$BUILD_NUMBER}"]\nallow_dirty = true\n',
            encoding="utf-8",
        )

        with inside_dir(tmp_path):
            args = ["bump", "pre_n", "--no-regex", "--search", "1.2.3.dev1+b567"]
            result: Result = CliRunner().invoke(cli.cli, args)

        assert result.exit_code == 0, result.output
        data = tomlkit.parse(config_path.read_text())
        assert data["project"]["version"] == "1.2.3.dev2+b568"
        assert data["tool"]["bumpversion"]["current_version"] == "1.2.3.dev2+b568"

    def test_dynamic_pep621_value_never_updated(self, tmp_path: Path, caplog):
        """Never update project.version if it is dynamic."""
        # Arrange
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text(
            dedent(
                """
                [project]
                dynamic = ["version"]

                [tool.bumpversion]
                current_version = "0.1.26"
                allow_dirty = true
                commit = true

                [tool.othertool]
                bake_cookies = true
                ignore-words-list = "sugar, salt, flour"

                [tool.other-othertool]
                version = "0.1.26"
                """
            ),
            encoding="utf-8",
        )

        # Act
        runner: CliRunner = CliRunner()
        with inside_dir(tmp_path):
            result: Result = runner.invoke(
                cli.cli,
                ["bump", "-vv", "minor"],
            )

        if result.exit_code != 0:
            print(caplog.text)
            print("Here is the output:")
            print(result.output)
            import traceback

            print(traceback.print_exception(result.exc_info[1]))

        # Assert
        assert result.exit_code == 0
        assert config_path.read_text() == dedent(
            """
            [project]
            dynamic = ["version"]

            [tool.bumpversion]
            current_version = "0.2.0"
            allow_dirty = true
            commit = true

            [tool.othertool]
            bake_cookies = true
            ignore-words-list = "sugar, salt, flour"

            [tool.other-othertool]
            version = "0.1.26"
            """
        )


def test_changes_to_files_are_committed(git_repo: Path, caplog):
    """Any files changed during the bump are committed."""
    # Arrange
    config_path = git_repo / ".bumpversion.toml"
    config_path.write_text(
        dedent(
            """
            [tool.bumpversion]
            current_version = "0.1.26"
            tag_name = "{new_version}"
            commit = true

            [[tool.bumpversion.files]]
            glob = "helm/charts/*/Chart.yaml"

            """
        ),
        encoding="utf-8",
    )
    chart_contents = dedent(
        """
        appVersion: 0.1.26
        version: 0.1.26

        """
    )
    chart1_path = git_repo / "helm" / "charts" / "somechart" / "Chart.yaml"
    chart2_path = git_repo / "helm" / "charts" / "otherchart" / "Chart.yaml"
    chart1_path.parent.mkdir(parents=True, exist_ok=True)
    chart1_path.write_text(chart_contents, encoding="utf-8")
    chart2_path.parent.mkdir(parents=True, exist_ok=True)
    chart2_path.write_text(chart_contents, encoding="utf-8")

    with inside_dir(git_repo):
        run_command(["git", "add", str(chart1_path), str(chart2_path), str(config_path)])
        run_command(["git", "commit", "-m", "Initial commit"])
        run_command(["git", "tag", "0.1.26"])

    # Act
    runner: CliRunner = CliRunner()
    with inside_dir(git_repo):
        result: Result = runner.invoke(
            cli.cli,
            ["bump", "-vv", "minor"],
        )

    if result.exit_code != 0:
        print(caplog.text)
        print("Here is the output:")
        print(result.output)
        import traceback

        print(traceback.print_exception(result.exc_info[1]))

    # Assert
    assert result.exit_code == 0
    assert config_path.read_text() == dedent(
        """
        [tool.bumpversion]
        current_version = "0.2.0"
        tag_name = "{new_version}"
        commit = true

        [[tool.bumpversion.files]]
        glob = "helm/charts/*/Chart.yaml"

        """
    )
    assert chart1_path.read_text() == dedent(
        """
        appVersion: 0.2.0
        version: 0.2.0

        """
    )
    assert chart2_path.read_text() == dedent(
        """
        appVersion: 0.2.0
        version: 0.2.0

        """
    )
    with inside_dir(git_repo):
        status = run_command(["git", "status", "--porcelain"])
        assert status.stdout == ""


def test_empty_files_config_is_ignored(git_repo: Path, caplog):
    """An empty files config should be ignored."""
    # Arrange
    config_path = git_repo / ".bumpversion.toml"
    config_path.write_text(
        dedent(
            """
            [tool.bumpversion]
            current_version = "0.1.26"
            tag_name = "{new_version}"
            commit = true

            [[tool.bumpversion.files]]

            """
        ),
        encoding="utf-8",
    )
    with inside_dir(git_repo):
        run_command(["git", "add", str(config_path)])
        run_command(["git", "commit", "-m", "Initial commit"])
        run_command(["git", "tag", "0.1.26"])

    # Act
    runner: CliRunner = CliRunner()
    with inside_dir(git_repo):
        result: Result = runner.invoke(
            cli.cli,
            ["bump", "-vv", "minor"],
        )

    if result.exit_code != 0:
        print(caplog.text)
        print("Here is the output:")
        print(result.output)
        import traceback

        print(traceback.print_exception(*result.exc_info))

    # Assert
    assert result.exit_code == 0


def test_changes_are_committed_on_a_detached_head(git_repo: Path):
    """A CI checkout is usually a detached HEAD, the changed files must still be committed."""
    # Arrange
    config_path = git_repo / ".bumpversion.toml"
    config_path.write_text(
        dedent(
            """
            [tool.bumpversion]
            current_version = "0.1.26"
            commit = true
            """
        ),
        encoding="utf-8",
    )

    with inside_dir(git_repo):
        run_command(["git", "add", str(config_path)])
        run_command(["git", "commit", "-m", "Initial commit"])
        run_command(["git", "checkout", "--detach"])

    # Act
    runner: CliRunner = CliRunner()
    with inside_dir(git_repo):
        result: Result = runner.invoke(cli.cli, ["bump", "minor"])

    # Assert
    assert result.exit_code == 0, result.output
    assert 'current_version = "0.2.0"' in config_path.read_text()
    with inside_dir(git_repo):
        assert run_command(["git", "status", "--porcelain"]).stdout == ""
        assert run_command(["git", "log", "-1", "--format=%s"]).stdout.strip() == "Bump version: 0.1.26 → 0.2.0"
