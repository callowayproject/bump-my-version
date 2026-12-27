"""File processing tests."""

import shutil
from datetime import datetime
from difflib import context_diff
from pathlib import Path
from textwrap import dedent

import pytest
import tomlkit
from pytest import param

from bumpversion import bump, config, exceptions, files
from bumpversion.config.models import FileChange
from bumpversion.context import get_context
from bumpversion.exceptions import VersionNotFoundError
from bumpversion.versioning.version_config import VersionConfig
from tests.conftest import get_config_data, inside_dir


def test_do_bump_uses_correct_serialization_for_tag_and_commit_messages(git_repo: Path, fixtures_path: Path, caplog):
    """The tag and commit messages should use the root configured serialization."""
    import subprocess
    import logging

    caplog.set_level(logging.INFO)

    csharp_path = fixtures_path / "csharp"
    dst_path: Path = shutil.copytree(csharp_path, git_repo / "csharp")
    subprocess.check_call(["git", "add", "."], cwd=git_repo)
    subprocess.check_call(["git", "commit", "-m", "Initial commit"], cwd=git_repo)
    subprocess.check_call(["git", "tag", "3.1.0-rc+build.1031"], cwd=git_repo)

    with inside_dir(dst_path):
        config_file = dst_path.joinpath(".bumpversion.toml")
        conf = config.get_configuration(config_file=config_file)
        bump.do_bump("patch", None, conf, config_file, dry_run=True)

    assert "Bump version: 3.1.0-rc+build.1031 -> 3.1.1" in caplog.text


class TestModifyFiles:
    """Tests for the modify_files function."""

    def test_raises_correct_missing_version_string(self, tmp_path: Path, fixtures_path: Path):
        """When a file is missing the version string, the error should indicate the correct serialization missing."""
        csharp_path = fixtures_path / "csharp"
        dst_path: Path = shutil.copytree(csharp_path, tmp_path / "csharp")

        with inside_dir(dst_path):
            conf = config.get_configuration(config_file=dst_path.joinpath(".bumpversion.toml"))
            version_config = VersionConfig(conf.parse, conf.serialize, conf.search, conf.replace, conf.parts)
            current_version = version_config.parse(conf.current_version)
            dst_path.joinpath("Version.csv").write_text("1;3-1;0;rc;build.1031", encoding="utf-8")

            major_version = current_version.bump("patch")
            ctx = get_context(conf)

            configured_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

            with pytest.raises(VersionNotFoundError) as e:
                files.modify_files(configured_files, current_version, major_version, ctx)
                assert e.message.startswith("Did not find '1;3;1;0;rc;build.1031'")

    def test_non_matching_search_does_not_modify_file(self, tmp_path: Path):
        """If the search string is not found in the file, do nothing."""
        changelog_path = tmp_path / "CHANGELOG.md"
        changelog_content = dedent(
            """
        # Unreleased

        * bullet point A prep for 1.0.3

        # Release v'older' (2019-09-17)

        * bullet point B
        """
        )
        changelog_path.write_text(changelog_content, encoding="utf-8")

        overrides = {
            "current_version": "1.0.3",
            "files": [
                {
                    "filename": str(changelog_path),
                    "search": "Not-yet-released",
                    "replace": "Release v{new_version} ({now:%Y-%m-%d})",
                }
            ],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)
        with pytest.raises(exceptions.VersionNotFoundError, match="Did not find 'Not-yet-released' in file:"):
            files.modify_files(configured_files, current_version, new_version, get_context(conf))

        assert changelog_path.read_text() == changelog_content

    def test_failing_file_leaves_every_file_untouched(self, tmp_path: Path):
        """When a later file cannot be changed, the files before it are not written either."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("1.2.3", encoding="utf-8")
        changelog_path = tmp_path / "CHANGELOG.md"
        changelog_path.write_text("# 1.2.3\n", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [
                {"filename": str(version_path)},
                {"filename": str(changelog_path), "search": "# Unreleased", "replace": "# {new_version}"},
            ],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        with pytest.raises(VersionNotFoundError, match="Did not find '# Unreleased'"):
            files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert version_path.read_text() == "1.2.3"
        assert changelog_path.read_text() == "# 1.2.3\n"

    def test_missing_file_leaves_every_file_untouched(self, tmp_path: Path):
        """When a later file does not exist, the files before it are not written either."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("1.2.3", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [{"filename": str(version_path)}, {"filename": str(tmp_path / "missing.txt")}],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        with pytest.raises(FileNotFoundError):
            files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert version_path.read_text() == "1.2.3"

    def test_changes_to_the_same_file_are_chained(self, tmp_path: Path):
        """A change may search for what an earlier change to the same file has just written."""
        # Arrange
        changelog_path = tmp_path / "CHANGELOG.md"
        changelog_path.write_text("# Unreleased\n\n# 1.2.3\n", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [
                {"filename": str(changelog_path), "search": "# Unreleased", "replace": "# Pending {new_version}"},
                {"filename": str(changelog_path), "search": "# Pending {new_version}", "replace": "# {new_version}"},
            ],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert changelog_path.read_text() == "# 1.2.4\n\n# 1.2.3\n"

    def test_backslashes_in_replace_are_written_as_is(self, tmp_path: Path):
        """Backslashes in the replace text are not treated as escapes."""
        # Arrange
        path = tmp_path / "setup.iss"
        path.write_text("OutputDir=C:\\Users\\build\\app-1.2.3\n", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [
                {
                    "filename": str(path),
                    "search": "C:\\Users\\build\\app-{current_version}",
                    "replace": "C:\\Users\\build\\app-{new_version}",
                }
            ],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert path.read_text() == "OutputDir=C:\\Users\\build\\app-1.2.4\n"

    def test_backreferences_in_replace_expand_with_regex(self, tmp_path: Path):
        """With regex on, the replace text is a regex template and backreferences expand."""
        # Arrange
        path = tmp_path / "a.txt"
        path.write_text("app-1.2.3\n", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [
                {
                    "filename": str(path),
                    "regex": True,
                    "search": "(?P<p>app-){current_version}",
                    "replace": "\\g<p>{new_version}",
                }
            ],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert path.read_text() == "app-1.2.4\n"

    def test_dry_run_writes_nothing(self, tmp_path: Path):
        """A dry run computes the changes but does not write them."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("1.2.3", encoding="utf-8")

        conf, version_config, current_version = get_config_data(
            {"current_version": "1.2.3", "files": [{"filename": str(version_path)}]}
        )
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        files.modify_files(configured_files, current_version, new_version, get_context(conf), dry_run=True)

        # Assert
        assert version_path.read_text() == "1.2.3"

    @pytest.mark.parametrize(
        "ignore_option",
        [
            param({"ignore_missing_file": True}, id="missing-file"),
            param({"ignore_missing_version": True}, id="no-version"),
        ],
    )
    def test_ignored_files_do_not_stop_the_other_files_from_being_written(self, tmp_path: Path, ignore_option: dict):
        """A file that is ignored (missing, or without the version) is skipped; the others are still changed."""
        # Arrange
        first_path = tmp_path / "FIRST"
        first_path.write_text("1.2.3", encoding="utf-8")
        ignored_path = tmp_path / "IGNORED"
        if "ignore_missing_version" in ignore_option:
            ignored_path.write_text("nothing here", encoding="utf-8")
        last_path = tmp_path / "LAST"
        last_path.write_text("1.2.3", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [
                {"filename": str(first_path)},
                {"filename": str(ignored_path), **ignore_option},
                {"filename": str(last_path)},
            ],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        # Act
        files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert first_path.read_text() == "1.2.4"
        assert last_path.read_text() == "1.2.4"

    def test_failing_write_restores_the_files_already_written(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """When writing a file fails, the files written before it get their original contents back."""
        # Arrange
        first_path = tmp_path / "FIRST"
        first_path.write_text("1.2.3", encoding="utf-8")
        second_path = tmp_path / "SECOND"
        second_path.write_text("1.2.3", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [{"filename": str(first_path)}, {"filename": str(second_path)}],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        real_write = files.ConfiguredFile.write_file_contents

        def failing_write(self, contents: str) -> None:
            if self.file_change.filename == str(second_path) and contents == "1.2.4":
                raise OSError("disk full")
            real_write(self, contents)

        monkeypatch.setattr(files.ConfiguredFile, "write_file_contents", failing_write)

        # Act
        with pytest.raises(OSError, match="disk full"):
            files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert first_path.read_text() == "1.2.3"
        assert second_path.read_text() == "1.2.3"

    def test_failing_restore_is_logged_and_the_write_error_is_raised(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ):
        """When restoring a file also fails, the file is named in the log and the original error still propagates."""
        # Arrange
        first_path = tmp_path / "FIRST"
        first_path.write_text("1.2.3", encoding="utf-8")
        second_path = tmp_path / "SECOND"
        second_path.write_text("1.2.3", encoding="utf-8")

        overrides = {
            "current_version": "1.2.3",
            "files": [{"filename": str(first_path)}, {"filename": str(second_path)}],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        configured_files = files.resolve_file_config(conf.files, version_config)

        real_write = files.ConfiguredFile.write_file_contents

        def failing_write(self, contents: str) -> None:
            if self.file_change.filename == str(second_path) or contents == "1.2.3":
                raise OSError("disk full")
            real_write(self, contents)

        monkeypatch.setattr(files.ConfiguredFile, "write_file_contents", failing_write)

        # Act
        with pytest.raises(OSError, match="disk full"):
            files.modify_files(configured_files, current_version, new_version, get_context(conf))

        # Assert
        assert f"Could not restore '{first_path}'" in caplog.text

    @pytest.mark.parametrize(
        ["global_value", "file_value", "should_raise"],
        [
            param(True, True, False, id="ignore global and file"),
            param(True, False, True, id="ignore global only"),
            param(False, True, False, id="ignore file only"),
            param(False, False, True, id="ignore none"),
        ],
    )
    def test_ignore_missing_version_ignores_correctly(
        self, global_value: bool, file_value: bool, should_raise: bool, tmp_path: Path
    ) -> None:
        """Evaluate the various configurations of ignore_missing_version."""
        # Arrange
        version_path = tmp_path / Path("VERSION")
        version_path.write_text("1.2.3", encoding="utf-8")

        overrides = {
            "current_version": "1.2.5",
            "ignore_missing_version": global_value,
            "files": [{"filename": str(version_path), "ignore_missing_version": file_value}],
        }
        with inside_dir(tmp_path):
            conf, version_config, current_version = get_config_data(overrides)
            new_version = current_version.bump("patch")
            cfg_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

            # Act
            if should_raise:
                with pytest.raises(VersionNotFoundError):
                    files.modify_files(cfg_files, current_version, new_version, get_context(conf))
            else:
                files.modify_files(cfg_files, current_version, new_version, get_context(conf))

        # Assert
        assert version_path.read_text() == "1.2.3"


class TestModifyFilesRegex:
    """Tests of regular expression search and replace in modify_files."""

    def test_regex_search_string_is_replaced(self, tmp_path: Path) -> None:
        """A regex search string is found and replaced."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("Release: 1234-56-78 '1.2.3'", encoding="utf-8")

        overrides = {
            "regex": True,
            "current_version": "1.2.3",
            "search": r"Release: \d{{4}}-\d{{2}}-\d{{2}} '{current_version}'",
            "replace": r"Release {now:%Y-%m-%d} '{new_version}'",
            "files": [{"filename": str(version_path)}],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        cfg_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

        # Act
        files.modify_files(cfg_files, current_version, new_version, get_context(conf))

        # Assert
        now = datetime.now().isoformat()[:10]
        assert version_path.read_text() == f"Release {now} '1.2.4'"

    def test_escaped_chars_are_respected(self, tmp_path: Path) -> None:
        """A search that uses escaped characters is respected in a regex search and replaces."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("## [Release] 1.2.3 1234-56-78", encoding="utf-8")

        overrides = {
            "regex": True,
            "current_version": "1.2.3",
            "search": r"## \[Release\] {current_version} \d{{4}}-\d{{2}}-\d{{2}}",
            "replace": r"## [Release] {new_version} {now:%Y-%m-%d}",
            "files": [{"filename": str(version_path)}],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        cfg_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

        # Act
        files.modify_files(cfg_files, current_version, new_version, get_context(conf))

        # Assert
        now = datetime.now().isoformat()[:10]
        assert version_path.read_text() == f"## [Release] 1.2.4 {now}"

    def test_search_in_toml(self, tmp_path: Path, fixtures_path: Path) -> None:
        """Tests how-to doc 'update-a-date.md'."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("__date__ = '1234-56-78'\n__version__ = '1.2.3'", encoding="utf-8")
        config_path = tmp_path / ".bumpversion.toml"
        shutil.copyfile(fixtures_path / "replace-date-config.toml", config_path)
        with inside_dir(tmp_path):
            conf = config.get_configuration(config_file=config_path)
            version_config = VersionConfig(conf.parse, conf.serialize, conf.search, conf.replace, conf.parts)
            current_version = version_config.parse(conf.current_version)

            new_version = current_version.bump("patch")
            cfg_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

            # Act
            files.modify_files(cfg_files, current_version, new_version, get_context(conf))

        # Assert
        now = datetime.now().isoformat()[:10]
        assert version_path.read_text() == f"__date__ = '{now}'\n__version__ = '1.2.4'"

    def test_caret_matches_beginning_of_line(self, tmp_path: Path, fixtures_path: Path) -> None:
        """A search that uses a caret to indicate the beginning of the line works correctly."""
        # Arrange
        config_path = tmp_path / ".bumpversion.toml"
        thingy_path = tmp_path / "thingy.yaml"
        shutil.copyfile(fixtures_path / "regex_with_caret.yaml", thingy_path)
        shutil.copyfile(fixtures_path / "regex_with_caret_config.toml", config_path)

        conf = config.get_configuration(config_file=config_path)
        version_config = VersionConfig(conf.parse, conf.serialize, conf.search, conf.replace, conf.parts)
        current_version = version_config.parse(conf.current_version)
        new_version = current_version.bump("patch")

        with inside_dir(tmp_path):
            cfg_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

            # Act
            files.modify_files(cfg_files, current_version, new_version, get_context(conf))

        # Assert
        assert (
            thingy_path.read_text()
            == "version: 1.0.1\ndependencies:\n- name: kube-prometheus-stack\n  version: 1.0.0\n"
        )

    def test_bad_regex_falls_back_to_string_search(self, tmp_path: Path, caplog) -> None:
        """A search string not meant to be a regex is still found and replaced."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("Score: A+ ( '1.2.3'", encoding="utf-8")

        overrides = {
            "regex": True,
            "current_version": "1.2.3",
            "search": r"Score: A+ ( '{current_version}'",
            "replace": r"Score: A+ ( '{new_version}'",
            "files": [{"filename": str(version_path)}],
        }
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        cfg_files = [files.ConfiguredFile(file_cfg, version_config) for file_cfg in conf.files]

        # Act
        files.modify_files(cfg_files, current_version, new_version, get_context(conf))

        # Assert
        assert version_path.read_text() == "Score: A+ ( '1.2.4'"
        assert "Invalid regex" in caplog.text


class TestDataFileUpdater:
    """Tests for the DataFileUpdater class."""

    def test_backslashes_in_replace_are_written_as_is(self, tmp_path: Path) -> None:
        """Backslashes in the replace text of a key path are not treated as escapes."""
        # Arrange
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text('[tool.app]\noutput = "C:\\\\build\\\\app-1.2.3"\n', encoding="utf-8")

        overrides = {"current_version": "1.2.3"}
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        datafile_config = FileChange(
            filename=str(config_path),
            key_path="tool.app.output",
            search="C:\\build\\app-{current_version}",
            replace="C:\\build\\app-{new_version}",
            regex=False,
            ignore_missing_version=conf.ignore_missing_version,
            ignore_missing_file=conf.ignore_missing_files,
            serialize=conf.serialize,
            parse=conf.parse,
        )

        # Act
        files.DataFileUpdater(datafile_config, version_config.part_configs).update_file(
            current_version, new_version, get_context(conf)
        )

        # Assert
        assert tomlkit.parse(config_path.read_text())["tool"]["app"]["output"] == "C:\\build\\app-1.2.4"

    def test_key_path_repeating_a_table_name_keeps_the_table(self, tmp_path: Path) -> None:
        """A key path whose last key repeats an earlier table name only changes that key."""
        # Arrange
        config_path = tmp_path / "pyproject.toml"
        config_path.write_text('[tool.docs.version]\nversion = "1.2.3"\nsource = "file"\n', encoding="utf-8")

        overrides = {"current_version": "1.2.3"}
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        datafile_config = FileChange(
            filename=str(config_path),
            key_path="tool.docs.version.version",
            search=conf.search,
            replace=conf.replace,
            regex=conf.regex,
            ignore_missing_version=conf.ignore_missing_version,
            ignore_missing_file=conf.ignore_missing_files,
            serialize=conf.serialize,
            parse=conf.parse,
        )

        # Act
        files.DataFileUpdater(datafile_config, version_config.part_configs).update_file(
            current_version, new_version, get_context(conf)
        )

        # Assert
        assert tomlkit.parse(config_path.read_text())["tool"]["docs"]["version"] == {
            "version": "1.2.4",
            "source": "file",
        }

    def test_update_file_does_not_modify_non_toml_files(self, tmp_path: Path) -> None:
        """A non-TOML file is not modified."""
        # Arrange
        version_path = tmp_path / "VERSION"
        version_path.write_text("1.2.3", encoding="utf-8")

        overrides = {"current_version": "1.2.3", "files": [{"filename": str(version_path)}]}
        conf, version_config, current_version = get_config_data(overrides)
        new_version = current_version.bump("patch")
        datafile_config = FileChange(
            filename=str(version_path),
            key_path="",
            search=conf.search,
            replace=conf.replace,
            regex=conf.regex,
            ignore_missing_version=conf.ignore_missing_version,
            ignore_missing_file=conf.ignore_missing_files,
            serialize=conf.serialize,
            parse=conf.parse,
        )

        # Act
        files.DataFileUpdater(datafile_config, version_config.part_configs).update_file(
            current_version, new_version, get_context(conf)
        )

        # Assert
        assert version_path.read_text() == "1.2.3"

    def test_update_replaces_key(self, tmp_path: Path, fixtures_path: Path) -> None:
        """A key specific key is replaced and nothing else is touched."""
        # Arrange
        config_path = tmp_path / "pyproject.toml"
        fixture_path = fixtures_path / "partial_version_strings.toml"
        shutil.copy(fixture_path, config_path)

        contents_before = config_path.read_text()
        conf = config.get_configuration(config_file=config_path, files=[{"filename": str(config_path)}])
        version_config = VersionConfig(conf.parse, conf.serialize, conf.search, conf.replace, conf.parts)
        current_version = version_config.parse(conf.current_version)
        new_version = current_version.bump("minor")
        datafile_config = FileChange(
            filename=str(config_path),
            key_path="tool.bumpversion.current_version",
            search=conf.search,
            replace=conf.replace,
            regex=conf.regex,
            ignore_missing_version=conf.ignore_missing_version,
            ignore_missing_file=conf.ignore_missing_files,
            serialize=conf.serialize,
            parse=conf.parse,
        )

        # Act
        files.DataFileUpdater(datafile_config, version_config.part_configs).update_file(
            current_version, new_version, get_context(conf)
        )

        # Assert
        contents_after = config_path.read_text()
        toml_data = tomlkit.parse(config_path.read_text()).unwrap()
        actual_difference = list(
            context_diff(
                contents_before.splitlines(),
                contents_after.splitlines(),
                fromfile="before",
                tofile="after",
                n=0,
                lineterm="",
            )
        )
        expected_difference = [
            "*** before",
            "--- after",
            "***************",
            "*** 28 ****",
            '! current_version = "0.0.2"',
            "--- 28 ----",
            '! current_version = "0.1.0"',
        ]
        assert actual_difference == expected_difference
        assert toml_data["tool"]["pdm"]["dev-dependencies"]["lint"] == ["ruff==0.0.292"]
        assert toml_data["tool"]["bumpversion"]["current_version"] == "0.1.0"

    @pytest.mark.parametrize("newline", [param("\n", id="LF"), param("\r\n", id="CRLF")])
    def test_update_keeps_line_endings(self, tmp_path: Path, newline: str) -> None:
        """The file keeps its line endings, whatever the platform's default line ending is."""
        # Arrange
        contents = '[tool.bumpversion]\ncurrent_version = "1.2.3"\n\n[tool.other]\nkey = "value"\n'
        config_path = tmp_path / ".bumpversion.toml"
        config_path.write_bytes(contents.replace("\n", newline).encode("utf-8"))

        conf, version_config, current_version = get_config_data({"current_version": "1.2.3"})
        new_version = current_version.bump("patch")
        datafile_config = FileChange(
            filename=str(config_path),
            key_path="tool.bumpversion.current_version",
            search=conf.search,
            replace=conf.replace,
            regex=conf.regex,
            ignore_missing_version=conf.ignore_missing_version,
            ignore_missing_file=conf.ignore_missing_files,
            serialize=conf.serialize,
            parse=conf.parse,
        )

        # Act
        files.DataFileUpdater(datafile_config, version_config.part_configs).update_file(
            current_version, new_version, get_context(conf)
        )

        # Assert
        expected = contents.replace("1.2.3", "1.2.4").replace("\n", newline)
        assert config_path.read_bytes() == expected.encode("utf-8")


class TestReferencesVersion:
    """Tests for the references_version function."""

    @pytest.mark.parametrize(
        ("pattern", "prefix", "expected"),
        [
            param("{current_version}", "current_", True, id="current-version"),
            param("version = {current_major}.{current_minor}", "current_", True, id="current-components"),
            param("^## {current_version} \\(\\d{{4}}\\)", "current_", True, id="regex-with-escaped-braces"),
            param("## {new_version} ({now:%Y})", "new_", True, id="new-version-and-date"),
            param("## Unreleased", "current_", False, id="plain-text"),
            param("**unreleased**", "current_", False, id="asterisks"),
            param("{new_version} {{current_version}}", "current_", False, id="other-prefix-and-escaped-braces"),
            param("## {now:%Y-%m-%d}", "new_", False, id="date-only"),
        ],
    )
    def test_counts_only_version_fields_with_the_prefix(self, pattern: str, prefix: str, expected: bool) -> None:
        """Other fields, escaped braces and plain text do not count."""
        assert files.references_version(pattern, prefix) is expected
