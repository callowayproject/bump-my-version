"""Test configuration parsing."""

import difflib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner, Result
from pytest import LogCaptureFixture, TempPathFactory, param

import bumpversion.config.utils
from bumpversion import config, cli
from bumpversion.config.files import CONFIG_FILE_SEARCH_ORDER, find_config_file
from bumpversion.context import get_context
from tests.conftest import get_config_data, inside_dir


class TestFindConfigFile:
    """Tests for finding the config file."""

    class TestWhenExplictConfigFileIsPassed:
        """Tests for when an explicit config file is passed."""

        def test_returns_path_to_existing_file(self, tmp_path: Path) -> None:
            """If an explicit config file is passed, it should be returned."""
            cfg_file = tmp_path / "bump.toml"
            cfg_file.write_text('[tool.bumpversion]\ncurrent_version = "1.0.0"', encoding="utf-8")
            assert find_config_file(cfg_file) == cfg_file

        def test_returns_none_when_missing_file(self, tmp_path: Path) -> None:
            """If an explicit config file is passed, it should be returned."""
            cfg_file = tmp_path / "bump.toml"
            assert find_config_file(cfg_file) is None

        def test_returns_a_malformed_file_instead_of_treating_it_as_absent(self, tmp_path: Path) -> None:
            """A malformed explicit file is returned so reading it can report the parse error."""
            cfg_file = tmp_path / "bump.toml"
            cfg_file.write_text("this is [not toml", encoding="utf-8")
            assert find_config_file(cfg_file) == cfg_file

    class TestWhenNoExplicitConfigFileIsPassed:
        """Tests for when no explicit config file is passed."""

        @pytest.mark.parametrize(
            ["cfg_file_name"],
            (param(item, id=item) for item in CONFIG_FILE_SEARCH_ORDER),
        )
        def test_returns_path_to_existing_default_file(self, tmp_path: Path, cfg_file_name: str) -> None:
            """If no explicit config file is passed, it returns the path to an existing expected file."""
            cfg_file = tmp_path / cfg_file_name
            cfg_file.write_text('[tool.bumpversion]\ncurrent_version = "1.0.0"', encoding="utf-8")
            with inside_dir(tmp_path):
                assert find_config_file() == cfg_file

        def test_returns_none_when_missing_file(self, tmp_path: Path) -> None:
            """If an explicit config file is passed, it should be returned."""
            with inside_dir(tmp_path):
                assert find_config_file() is None

        @pytest.mark.parametrize(
            "cfg_file_name",
            [".bumpversion.toml", ".bumpversion.cfg", "pyproject.toml"],
        )
        def test_invalid_utf8_file_does_not_raise(self, tmp_path: Path, cfg_file_name: str) -> None:
            """Invalid UTF-8 discovery candidates are treated as no match."""
            (tmp_path / cfg_file_name).write_bytes(b"\xff\xfe\x00bad\n")
            with inside_dir(tmp_path):
                assert find_config_file() is None

        def test_returns_path_to_existing_file_in_correct_order(self, tmp_path: Path) -> None:
            """If no explicit config file is passed, it returns the path to an existing expected file."""
            expected_order = list(CONFIG_FILE_SEARCH_ORDER)[:]  # make a copy so we can mutate it
            cfg_file_paths = [tmp_path / cfg_file_name for cfg_file_name in expected_order]
            for cfg_file in cfg_file_paths:  # create all the files
                cfg_file.write_text('[tool.bumpversion]\ncurrent_version = "1.0.0"', encoding="utf-8")

            with inside_dir(tmp_path):
                while expected_order:
                    expected_file = expected_order.pop(0)  # the top item in the list is the next expected file
                    expected_path = tmp_path / expected_file
                    assert find_config_file() == expected_path
                    expected_path.unlink()  # remove the file so it doesn't get found again


class TestFindPyprojectConfig:
    """Tests for discovering pyproject.toml by parsing it."""

    def test_files_only_table_is_discovered(self, tmp_path: Path) -> None:
        """A pyproject.toml containing only `[[tool.bumpversion.files]]` is found."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[[tool.bumpversion.files]]\nfilename = "README.md"\n', encoding="utf-8")
        with inside_dir(tmp_path):
            assert find_config_file() == pyproject

    def test_bare_static_version_is_used_for_current_version(self, tmp_path: Path) -> None:
        """A bare pyproject.toml with a static `project.version` supplies the current version."""
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nname = "x"\nversion = "1.3.1"\n', encoding="utf-8")
        with inside_dir(tmp_path):
            found = find_config_file()
            assert found == pyproject
            assert config.get_configuration(found).current_version == "1.3.1"

    def test_dynamic_version_is_not_a_source(self, tmp_path: Path) -> None:
        """A pyproject.toml with a dynamic version and no bumpversion config is ignored."""
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\ndynamic = ["version"]\n', encoding="utf-8")
        with inside_dir(tmp_path):
            assert find_config_file() is None

    def test_bumpversion_toml_takes_precedence(self, tmp_path: Path) -> None:
        """A `.bumpversion.toml` wins over a pyproject.toml with a static version."""
        (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.3.1"\n', encoding="utf-8")
        bump = tmp_path / ".bumpversion.toml"
        bump.write_text('[tool.bumpversion]\ncurrent_version = "1.0.0"\n', encoding="utf-8")
        with inside_dir(tmp_path):
            assert find_config_file() == bump

    @pytest.mark.parametrize(
        "content",
        [
            "this is [not toml",
            "tool = 1\nproject = 1\n",
            "tool = []\nproject = []\n",
            "project = []\n[tool]\nbumpversion = 3\n",
            "[tool]\nbumpversion = []\n",
            'project = "x"\n',
        ],
    )
    def test_malformed_input_does_not_raise(self, tmp_path: Path, content: str) -> None:
        """Invalid TOML or non-mapping `tool`/`project` values are treated as no match."""
        (tmp_path / "pyproject.toml").write_text(content, encoding="utf-8")
        with inside_dir(tmp_path):
            assert find_config_file() is None


class TestReadConfigFile:
    """Tests for reading the config file."""

    class TestWhenExplictConfigFileIsPassed:
        def test_returns_empty_dict_when_missing_file(
            self, tmp_path_factory: TempPathFactory, caplog: LogCaptureFixture
        ) -> None:
            """If an explicit config file is passed and doesn't exist, it returns an empty dict."""
            caplog.set_level("INFO")
            tmp_path = tmp_path_factory.mktemp("explicit-file-passed-")
            cfg_file = tmp_path / "bump.toml"
            with inside_dir(tmp_path):
                assert config.read_config_file(cfg_file) == {}
                assert "Configuration file not found" in caplog.text

        def test_emits_warning_when_missing_file(self, tmp_path_factory: TempPathFactory, caplog: LogCaptureFixture) -> None:
            """If an explicit config file is passed, it should be returned."""
            caplog.set_level("INFO")
            config.read_config_file()
            assert caplog.records[0].levelname == "WARNING"
            assert "No configuration file found" in caplog.records[0].message

        def test_returns_dict_of_cfg_file(self, fixtures_path: Path) -> None:
            """Files with a .cfg suffix is parsed into a dict and returned."""
            cfg_file = fixtures_path / "basic_cfg.cfg"
            expected = json.loads(fixtures_path.joinpath("basic_cfg_expected.json").read_text())
            assert config.read_config_file(cfg_file) == expected

        def test_returns_dict_of_toml_file(self, fixtures_path: Path) -> None:
            """Files with a .toml suffix is parsed into a dict and returned."""
            cfg_file = fixtures_path / "basic_cfg.toml"
            expected = json.loads(fixtures_path.joinpath("basic_cfg_expected.json").read_text())
            assert config.read_config_file(cfg_file) == expected

        def test_returns_empty_dict_with_unknown_suffix(
            self, tmp_path_factory: TempPathFactory, caplog: LogCaptureFixture
        ) -> None:
            """Files with an unknown suffix return an empty dict."""
            caplog.set_level("INFO")
            tmp_path = tmp_path_factory.mktemp("explicit-file-passed-")
            cfg_file = tmp_path / "basic_cfg.unknown"
            cfg_file.write_text('[tool.bumpversion]\ncurrent_version = "1.0.0"', encoding="utf-8")
            with inside_dir(tmp_path):
                assert config.read_config_file(cfg_file) == {}
            assert "Unknown config file suffix" in caplog.text

        def test_raises_configuration_error_for_malformed_toml(self, tmp_path: Path) -> None:
            """A malformed TOML file is reported with its path instead of being treated as absent."""
            cfg_file = tmp_path / "bump.toml"
            cfg_file.write_text("this is [not toml", encoding="utf-8")
            with pytest.raises(config.ConfigurationError) as excinfo:
                config.read_config_file(cfg_file)
            assert str(cfg_file) in str(excinfo.value)

        @pytest.mark.parametrize("filename", ["bump.toml", "bump.cfg"])
        def test_raises_configuration_error_for_non_utf8_file(self, tmp_path: Path, filename: str) -> None:
            """A config file that is not UTF-8 is reported with its path."""
            cfg_file = tmp_path / filename
            cfg_file.write_bytes(b"\xff\xfe\x00bad\n")
            with pytest.raises(config.ConfigurationError) as excinfo:
                config.read_config_file(cfg_file)
            assert str(cfg_file) in str(excinfo.value)
            assert "\n" not in str(excinfo.value)

        def test_reports_a_malformed_file_instead_of_a_missing_version(self, tmp_path: Path, runner) -> None:
            """The CLI reports the parse error rather than "Unable to determine the current version"."""
            cfg_file = tmp_path / "bump.toml"
            cfg_file.write_text("this is [not toml", encoding="utf-8")
            with inside_dir(tmp_path):
                result: Result = runner.invoke(cli.cli, ["show", "current_version", "--config-file", str(cfg_file)])
            assert result.exit_code == 2
            assert "Unable to parse the configuration file" in result.output
            assert "Unable to determine the current version" not in result.output

        @pytest.mark.parametrize("filename", ["bump.toml", "bump.cfg"])
        def test_reports_a_non_utf8_file_without_a_traceback(
            self, tmp_path: Path, runner: CliRunner, filename: str
        ) -> None:
            """A config file that is not UTF-8 is reported instead of producing a traceback."""
            cfg_file = tmp_path / filename
            cfg_file.write_bytes(b"\xff\xfe\x00bad\n")
            with inside_dir(tmp_path):
                result: Result = runner.invoke(cli.cli, ["show", "current_version", "--config-file", filename])
            assert result.exit_code == 2
            assert "Unable to parse the configuration file" in result.output
            assert filename in result.output
            assert "Traceback" not in result.output

        @pytest.mark.parametrize(
            ["filename", "contents"],
            [
                param("bump.cfg", "not an ini file\n", id="cfg-without-section-header"),
                param("bump.cfg", "[bumpversion]\n[bumpversion]\n", id="cfg-duplicate-section"),
                param("setup.cfg", "[bumpversion]\nmessage = 50%\n", id="cfg-bad-interpolation"),
                param("bump.toml", "tool = 1\n", id="toml-tool-not-a-table"),
                param("bump.toml", "[tool]\nbumpversion = 1\n", id="toml-bumpversion-not-a-table"),
            ],
        )
        @pytest.mark.parametrize(
            "command",
            [
                param(["show", "current_version"], id="show"),
                param(["bump", "patch", "--current-version", "1.0.0", "--allow-dirty"], id="bump"),
            ],
        )
        def test_reports_an_unusable_file_without_a_traceback(
            self, tmp_path: Path, runner: CliRunner, command: list, filename: str, contents: str
        ) -> None:
            """A file that cannot be used is reported as a configuration error naming the file."""
            cfg_file = tmp_path / filename
            cfg_file.write_text(contents, encoding="utf-8")
            with pytest.raises(config.ConfigurationError) as excinfo:
                config.read_config_file(cfg_file)
            assert str(cfg_file) in excinfo.value.message
            assert "\n" not in excinfo.value.message

            with inside_dir(tmp_path):
                result: Result = runner.invoke(cli.cli, [*command, "--config-file", filename])
            assert result.exit_code == 2
            assert filename in result.output

    class TestWhenNoConfigFileIsPassed:
        """Tests for when no explicit config file is passed."""

        def test_returns_empty_dict(self, caplog: LogCaptureFixture) -> None:
            """If no explicit config file is passed, it returns an empty dict."""
            caplog.set_level("INFO")
            assert config.read_config_file() == {}
            assert "No configuration file found." in caplog.text

        def test_finds_correct_file_from_multiple_options(self, tmp_path: Path):
            """If there are multiple config files, the first one with content wins."""
            setup_cfg = tmp_path / "setup.cfg"
            setup_cfg.write_text("[metadata]\nname: just-a-name\n", encoding="utf-8")
            bumpversion_cfg = tmp_path / ".bumpversion.cfg"
            bumpversion_cfg.write_text("\n", encoding="utf-8")
            pyproject_toml = tmp_path / "pyproject.toml"
            pyproject_toml.write_text(
                "[tool.bumpversion]\n"
                'current_version = "0.10.5"\n'
                'parse = "(?P<major>\\\\d+)\\\\.(?P<minor>\\\\d+)\\\\.(?P<patch>\\\\d+)(\\\\-(?P<release>[a-z]+))?"\n'
                "serialize = [\n"
                '    "{major}.{minor}.{patch}-{release}",\n'
                '    "{major}.{minor}.{patch}"\n'
                "]\n",
                encoding="utf-8",
            )
            with inside_dir(tmp_path):
                cfg_file = bumpversion.config.files.find_config_file()
                cfg = config.get_configuration(cfg_file)

            assert cfg.current_version == "0.10.5"
            assert cfg.parse == "(?P<major>\\d+)\\.(?P<minor>\\d+)\\.(?P<patch>\\d+)(\\-(?P<release>[a-z]+))?"
            assert cfg.serialize == ("{major}.{minor}.{patch}-{release}", "{major}.{minor}.{patch}")


TOML_EXPECTED_DIFF = (
    "*** \n"
    "--- \n"
    "***************\n"
    "*** 23 ****\n"
    '! current_version = "1.0.0"\n'
    "--- 23 ----\n"
    '! current_version = "1.0.1"\n'
)


@pytest.mark.parametrize(
    [
        "cfg_file_name",
    ],
    [
        ("pyproject.toml",),
    ],
)
def test_update_config_file(tmp_path: Path, cfg_file_name: str, fixtures_path: Path) -> None:
    """
    Make sure only the version string is updated in the config file.
    """
    expected_diff = TOML_EXPECTED_DIFF
    cfg_path = tmp_path / cfg_file_name
    orig_path = fixtures_path / f"basic_cfg{cfg_path.suffix}"
    cfg_path.write_text(orig_path.read_text(), encoding="utf-8")
    original_content = orig_path.read_text().splitlines(keepends=True)
    with inside_dir(tmp_path):
        cfg = config.get_configuration(cfg_path)
        ctx = get_context(cfg)
    current_version = cfg.version_config.parse("1.0.0")
    new_version = cfg.version_config.parse("1.0.1")
    bumpversion.config.files.update_config_file(cfg_path, cfg, current_version, new_version, ctx)
    new_content = cfg_path.read_text().splitlines(keepends=True)
    difference = difflib.context_diff(original_content, new_content, n=0)
    assert "".join(difference) == expected_diff


def test_pep440_config(git_repo: Path, fixtures_path: Path):
    """
    Check the PEP440 config file.
    """
    from bumpversion.context import get_context
    from bumpversion.bump import get_next_version
    from bumpversion import cli
    import subprocess

    # Arrange

    cfg_path = git_repo / "pyproject.toml"
    orig_path = fixtures_path / "pep440.toml"
    cfg_path.write_text(orig_path.read_text(), encoding="utf-8")
    version_path = git_repo / "VERSION"
    version_path.write_text("1.0.0", encoding="utf-8")
    readme_path = git_repo / "README.md"
    runner: CliRunner = CliRunner()

    with inside_dir(git_repo):
        subprocess.run(["git", "add", "VERSION"], check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial commit"], check=True, capture_output=True)
        subprocess.run(["git", "tag", "v1.0.0"], check=True, capture_output=True)

        cfg = config.get_configuration(cfg_path)
        ctx = get_context(cfg)
        version = cfg.version_config.parse(cfg.current_version)
        next_version = get_next_version(version, cfg, "patch", None)
        next_version_str = cfg.version_config.serialize(next_version, ctx)
        assert next_version_str == "1.0.1"

        subprocess.run(["git", "checkout", "-b", "my-really-LONG-branch_name"], check=True, capture_output=True)
        readme_path.write_text("This is my branch!", encoding="utf-8")
        result: Result = runner.invoke(cli.cli, ["bump", "dev_label", "--no-tag"])
        assert result.exit_code == 0
        cfg = config.get_configuration(cfg_path)
        assert cfg.current_version == "1.0.0.dev0+myreallylongbranchna"


@pytest.mark.parametrize(
    ["glob_pattern", "file_list"],
    [
        param("*.txt", {Path("file1.txt"), Path("file2.txt")}, id="simple-glob"),
        param("**/*.txt", {Path("file1.txt"), Path("file2.txt"), Path("directory/file3.txt")}, id="recursive-glob"),
    ],
)
def test_get_glob_files(glob_pattern: str, file_list: set, fixtures_path: Path):
    """Get glob files should return all the globbed files and nothing else."""
    overrides = {
        "current_version": "1.0.0",
        "parse": r"(?P<major>\d+)\.(?P<minor>\d+)(\.(?P<release>[a-z]+))?",
        "serialize": ["{major}.{minor}.{release}", "{major}.{minor}"],
        "files": [
            {
                "glob": glob_pattern,
            }
        ],
    }
    conf, version_config, current_version = get_config_data(overrides)
    with inside_dir(fixtures_path.joinpath("glob")):
        result = bumpversion.config.utils.resolve_glob_files(conf.files[0])

    assert len(result) == len(file_list)
    for f in result:
        assert Path(f.filename) in file_list


def test_file_overrides_config(fixtures_path: Path):
    """If a file has a different config, it should override the main config."""
    cfg_file = fixtures_path / "file_config_overrides.toml"
    with inside_dir(fixtures_path):
        conf = config.get_configuration(cfg_file)
    file_map = {f.filename: f for f in conf.files}
    assert file_map["should_contain_defaults.txt"].parse == conf.parse
    assert file_map["should_contain_defaults.txt"].serialize == conf.serialize
    assert file_map["should_contain_defaults.txt"].search == conf.search
    assert file_map["should_contain_defaults.txt"].replace == conf.replace
    assert file_map["should_contain_defaults.txt"].regex == conf.regex
    assert file_map["should_contain_defaults.txt"].ignore_missing_version == conf.ignore_missing_version

    assert file_map["should_override_search.txt"].parse == conf.parse
    assert file_map["should_override_search.txt"].serialize == conf.serialize
    assert file_map["should_override_search.txt"].search == "**unreleased**"
    assert file_map["should_override_search.txt"].replace == conf.replace
    assert file_map["should_override_search.txt"].regex == conf.regex
    assert file_map["should_override_search.txt"].ignore_missing_version == conf.ignore_missing_version

    assert file_map["should_override_replace.txt"].parse == conf.parse
    assert file_map["should_override_replace.txt"].serialize == conf.serialize
    assert file_map["should_override_replace.txt"].search == conf.search
    assert file_map["should_override_replace.txt"].replace == "**unreleased**"
    assert file_map["should_override_replace.txt"].regex == conf.regex
    assert file_map["should_override_replace.txt"].ignore_missing_version == conf.ignore_missing_version

    assert file_map["should_override_parse.txt"].parse == r"version(?P<major>\d+)"
    assert file_map["should_override_parse.txt"].serialize == conf.serialize
    assert file_map["should_override_parse.txt"].search == conf.search
    assert file_map["should_override_parse.txt"].replace == conf.replace
    assert file_map["should_override_parse.txt"].regex == conf.regex
    assert file_map["should_override_parse.txt"].ignore_missing_version == conf.ignore_missing_version

    assert file_map["should_override_serialize.txt"].parse == conf.parse
    assert file_map["should_override_serialize.txt"].serialize == ("{major}",)
    assert file_map["should_override_serialize.txt"].search == conf.search
    assert file_map["should_override_serialize.txt"].replace == conf.replace
    assert file_map["should_override_serialize.txt"].regex == conf.regex
    assert file_map["should_override_serialize.txt"].ignore_missing_version == conf.ignore_missing_version

    assert file_map["should_override_ignore_missing.txt"].parse == conf.parse
    assert file_map["should_override_ignore_missing.txt"].serialize == conf.serialize
    assert file_map["should_override_ignore_missing.txt"].search == conf.search
    assert file_map["should_override_ignore_missing.txt"].replace == conf.replace
    assert file_map["should_override_ignore_missing.txt"].regex == conf.regex
    assert file_map["should_override_ignore_missing.txt"].ignore_missing_version is False

    assert file_map["should_override_regex.txt"].parse == conf.parse
    assert file_map["should_override_regex.txt"].serialize == conf.serialize
    assert file_map["should_override_regex.txt"].search == conf.search
    assert file_map["should_override_regex.txt"].replace == conf.replace
    assert file_map["should_override_regex.txt"].regex is False
    assert file_map["should_override_regex.txt"].ignore_missing_version == conf.ignore_missing_version
