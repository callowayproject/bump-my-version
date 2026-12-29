import difflib
import json
from pathlib import Path
from textwrap import dedent

import pytest
from _pytest.mark import param

from bumpversion.config.files_legacy import read_ini_file, update_ini_config_file
from bumpversion import config
from ..conftest import inside_dir


@pytest.fixture(
    params=[
        "file",
        "file(suffix)",
        "file (suffix with space)",
        "file (suffix lacking closing paren",
    ]
)
def cfg_file_keyword(request):
    """Return multiple possible styles for the bumpversion:file keyword."""
    return request.param


@pytest.fixture(params=[".bumpversion.cfg", "setup.cfg"])
def cfg_file(request) -> str:
    """Return both config-file styles ('.bumpversion.cfg', 'setup.cfg')."""
    return request.param


@pytest.mark.parametrize(
    ["conf_file", "expected_file"],
    [
        param("basic_cfg.cfg", "basic_cfg_expected.json", id="ini basic cfg"),
        param("legacy_multiline_search.cfg", "legacy_multiline_search_expected.json", id="multiline search cfg"),
        param(
            "legacy_multiline_search_comma.cfg",
            "legacy_multiline_search_comma_expected.json",
            id="multiline search comma cfg",
        ),
    ],
)
def test_read_ini_file(conf_file: str, expected_file: str, fixtures_path: Path) -> None:
    """Parsing the config file should match the expected results."""
    result = read_ini_file(fixtures_path.joinpath(conf_file))
    expected = json.loads(fixtures_path.joinpath(expected_file).read_text())
    assert result == expected


def test_independent_falsy_value_in_config_does_not_bump_independently(tmp_path: Path):
    # tmp_path.joinpath("VERSION").write_text("2.1.0-5123")
    config_file = tmp_path.joinpath(".bumpversion.cfg")
    config_file.write_text(
        dedent(
            r"""
        [bumpversion]
        current_version: 2.1.0-5123
        parse = (?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)\-(?P<build>\d+)
        serialize = {major}.{minor}.{patch}-{build}

        [bumpversion:file:VERSION]

        [bumpversion:part:build]
        independent = 0
        """
        ),
        encoding="utf-8",
    )

    conf = config.get_configuration(config_file)
    assert conf.parts["build"].independent is False


def test_correct_interpolation_for_setup_cfg_files(tmp_path: Path, fixtures_path: Path):
    """
    Reported here: https://github.com/c4urself/bump2version/issues/21.
    """
    test_fixtures_path = fixtures_path.joinpath("interpolation")
    setup_cfg = config.get_configuration(test_fixtures_path.joinpath("setup.cfg"))
    bumpversion_cfg = config.get_configuration(test_fixtures_path.joinpath(".bumpversion.cfg"))
    pyproject_toml = config.get_configuration(test_fixtures_path.joinpath("pyproject.toml"))

    assert setup_cfg.replace == "{now:%m-%d-%Y} v. {new_version}"
    assert bumpversion_cfg.replace == "{now:%m-%d-%Y} v. {new_version}"
    assert pyproject_toml.replace == "{now:%m-%d-%Y} v. {new_version}"


CFG_EXPECTED_DIFF = (
    "*** \n"
    "--- \n"
    "***************\n"
    "*** 11 ****\n"
    "! current_version = 1.0.0\n"
    "--- 11 ----\n"
    "! current_version = 1.0.1\n"
)


@pytest.mark.parametrize(
    [
        "cfg_file_name",
    ],
    [
        (".bumpversion.cfg",),
        ("setup.cfg",),
    ],
)
def test_update_ini_config_file(tmp_path: Path, cfg_file_name: str, fixtures_path: Path) -> None:
    """
    Make sure only the version string is updated in the config file.
    """
    expected_diff = CFG_EXPECTED_DIFF
    cfg_path = tmp_path / cfg_file_name
    orig_path = fixtures_path / f"basic_cfg{cfg_path.suffix}"
    cfg_path.write_text(orig_path.read_text(), encoding="utf-8")
    original_content = orig_path.read_text().splitlines(keepends=True)

    update_ini_config_file(cfg_path, "1.0.0", "1.0.1")
    new_content = cfg_path.read_text().splitlines(keepends=True)
    difference = difflib.context_diff(original_content, new_content, n=0)
    assert "".join(difference) == expected_diff


@pytest.mark.parametrize("value", ["1.2.1", "1.2rc1", "1x2"])
def test_update_ini_config_file_ignores_partial_match(tmp_path: Path, value: str) -> None:
    """A value that merely starts with, or resembles, the current version is not replaced."""
    cfg_path = tmp_path / ".bumpversion.cfg"
    content = f"[bumpversion]\ncurrent_version = {value}\n"
    cfg_path.write_text(content, encoding="utf-8")

    update_ini_config_file(cfg_path, "1.2", "1.2.1")

    assert cfg_path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("newline", [param("\n", id="LF"), param("\r\n", id="CRLF")])
def test_update_ini_config_file_keeps_line_endings(tmp_path: Path, newline: str) -> None:
    """The config file keeps its line endings, whatever the platform's default line ending is."""
    # Arrange
    contents = "[bumpversion]\ncurrent_version = 1.0.0\ncommit = True\n"
    cfg_path = tmp_path / ".bumpversion.cfg"
    cfg_path.write_bytes(contents.replace("\n", newline).encode("utf-8"))

    # Act
    update_ini_config_file(cfg_path, "1.0.0", "1.0.1")

    # Assert
    expected = contents.replace("1.0.0", "1.0.1").replace("\n", newline)
    assert cfg_path.read_bytes() == expected.encode("utf-8")


@pytest.mark.parametrize(
    ["endings", "expected_ending"],
    [
        param(("\n", "\r", "\n"), "\n", id="stray-CR-in-LF"),
        param(("\r\n", "\n", "\r\n"), "\r\n", id="mostly-CRLF"),
        param(("\n", "\r\n", "\n"), "\n", id="mostly-LF"),
    ],
)
def test_update_ini_config_file_uses_most_common_line_ending(
    tmp_path: Path, endings: tuple, expected_ending: str
) -> None:
    """A file with mixed line endings is written with the most common one."""
    # Arrange
    lines = ["[bumpversion]", "current_version = 1.0.0", "commit = True"]
    cfg_path = tmp_path / ".bumpversion.cfg"
    cfg_path.write_bytes("".join(line + end for line, end in zip(lines, endings)).encode("utf-8"))

    # Act
    update_ini_config_file(cfg_path, "1.0.0", "1.0.1")

    # Assert
    expected = "".join(line + expected_ending for line in lines).replace("1.0.0", "1.0.1")
    assert cfg_path.read_bytes() == expected.encode("utf-8")


@pytest.mark.parametrize(
    ["config_version", "current_version", "new_version", "expected_version"],
    [
        param("1.2.3+build.4", "1.2.3+build.4", "1.2.3+build.5", "1.2.3+build.5", id="plus-sign-is-literal"),
        param("2.0.0", "1.2.3+build.4", "1.2.3+build.5", "2.0.0", id="other-version-is-left-alone"),
    ],
)
def test_update_ini_config_file_matches_current_version_literally(
    tmp_path: Path, config_version: str, current_version: str, new_version: str, expected_version: str
) -> None:
    """Regex characters in the current version, like `+`, match only themselves."""
    # Arrange
    cfg_path = tmp_path / ".bumpversion.cfg"
    cfg_path.write_text(f"[bumpversion]\ncurrent_version = {config_version}\ncommit = True\n", encoding="utf-8")

    # Act
    update_ini_config_file(cfg_path, current_version, new_version)

    # Assert
    expected = f"[bumpversion]\ncurrent_version = {expected_version}\ncommit = True\n"
    assert cfg_path.read_text(encoding="utf-8") == expected


def test_update_ini_config_file_after_value_with_brackets(tmp_path: Path) -> None:
    """A '[' in an option before current_version does not hide current_version."""
    # Arrange
    cfg_path = tmp_path / ".bumpversion.cfg"
    template = (
        "[bumpversion]\ncommit = True\n"
        "parse = (?P<major>\\d+)\\.(?P<minor>\\d+)(\\-(?P<release>[a-z]+))?\n"
        "current_version = {}\n"
    )
    cfg_path.write_text(template.format("1.2"), encoding="utf-8")

    # Act
    update_ini_config_file(cfg_path, "1.2", "1.3")

    # Assert
    assert cfg_path.read_text(encoding="utf-8") == template.format("1.3")


@pytest.mark.parametrize(
    "template",
    [
        param("[bumpversion]\n  current_version = {}\ncommit = True\n", id="indented-current-version"),
        param("[bumpversion]\n\tcommit = True\n\tcurrent_version = {}\n", id="indented-options"),
        param(" [bumpversion]\ncurrent_version = {}\n", id="indented-header"),
        param("[bumpversion]\nmessage = Bump\n\t[skip ci]\ncurrent_version = {}\n", id="bracket-continuation-line"),
        param("[bumpversion]\ncommit = True\n\n# note\ncurrent_version = {}\n", id="blank-and-comment-lines"),
    ],
)
def test_update_ini_config_file_finds_current_version(tmp_path: Path, template: str) -> None:
    """current_version in the [bumpversion] section is updated, indented or not."""
    # Arrange
    cfg_path = tmp_path / ".bumpversion.cfg"
    cfg_path.write_text(template.format("1.2"), encoding="utf-8")

    # Act
    update_ini_config_file(cfg_path, "1.2", "1.3")

    # Assert
    assert cfg_path.read_text(encoding="utf-8") == template.format("1.3")


@pytest.mark.parametrize(
    "content",
    [
        param("[bumpversion]\ncommit = True\n\n[other]\ncurrent_version = 1.2\n", id="next-section"),
        param("[bumpversion]\n  [other]\ncurrent_version = 1.2\n", id="indented-next-section"),
        param("[bumpversion]\n# note\n\t[other]\ncurrent_version = 1.2\n", id="indented-next-section-after-comment"),
    ],
)
def test_update_ini_config_file_ignores_current_version_in_other_sections(tmp_path: Path, content: str) -> None:
    """Only current_version in the [bumpversion] section is updated."""
    # Arrange
    cfg_path = tmp_path / ".bumpversion.cfg"
    cfg_path.write_text(content, encoding="utf-8")

    # Act
    update_ini_config_file(cfg_path, "1.2", "1.3")

    # Assert
    assert cfg_path.read_text(encoding="utf-8") == content


def test_file_keyword_with_suffix_is_accepted(tmp_path: Path, cfg_file: str, cfg_file_keyword: str):
    cfg_file_path = tmp_path / cfg_file
    cfg_file_path.write_text(
        "[bumpversion]\n"
        "current_version = 0.10.2\n"
        "new_version = 0.10.3\n"
        "[bumpversion:file (foobar):file2]\n"
        "search = version {current_version}\n"
        "replace = version {new_version}\n"
        f"[bumpversion:{cfg_file_keyword}:file2]\n"
        "search = The current version is {current_version}\n"
        "replace = The current version is {new_version}\n",
        encoding="utf-8",
    )
    with inside_dir(tmp_path):
        setup_cfg = config.get_configuration(cfg_file_path)
    assert len(setup_cfg.files) == 2
    assert all(f.filename == "file2" for f in setup_cfg.files)


def test_utf8_message_from_config_file(tmp_path: Path, cfg_file):
    cfg_path = tmp_path / cfg_file
    initial_config = (
        "[bumpversion]\n"
        "current_version = 500.0.0\n"
        "commit = True\n"
        "message = Nová verze: {current_version} ☃, {new_version} ☀\n"
    )
    cfg_path.write_bytes(initial_config.encode("utf-8"))

    with inside_dir(tmp_path):
        cfg = config.get_configuration(cfg_path)

    assert cfg.message == "Nová verze: {current_version} ☃, {new_version} ☀"


def test_current_version_is_always_a_string(tmp_path: Path):
    cfg_path = tmp_path / ".bumpversion.cfg"
    initial_config = (
        "[bumpversion]\n"
        "current_version = 2\n"
        "commit = False\n"
        "tag = False\n"
        "parse = (?P<major>\\d+)\n"
        "serialize = \n"
        "	{major}\n"
    )
    cfg_path.write_bytes(initial_config.encode("utf-8"))

    with inside_dir(tmp_path):
        cfg = config.get_configuration(cfg_path)

    assert cfg.current_version == "2"


def test_read_ini_file_keeps_text_options_as_text(tmp_path: Path):
    """Commas and number-like values in text options of a .cfg file are kept as written."""
    config_path = tmp_path / ".bumpversion.cfg"
    config_path.write_text(
        "[bumpversion]\n"
        "current_version = 1.10\n"
        "tag_message = Release {new_version}, was {current_version}\n"
        "\n"
        "[bumpversion:file:version.py]\n"
        'search = VERSION = ("{current_version}", "stable")\n'
        'replace = VERSION = ("{new_version}", "stable")\n',
        encoding="utf-8",
    )

    result = read_ini_file(config_path)

    assert result["current_version"] == "1.10"
    assert result["tag_message"] == "Release {new_version}, was {current_version}"
    assert result["files"][0]["search"] == 'VERSION = ("{current_version}", "stable")'
    assert result["files"][0]["replace"] == 'VERSION = ("{new_version}", "stable")'


def test_read_ini_file_reads_none_for_nullable_text_options(tmp_path: Path):
    """A literal `None` still unsets `tag_message` and `commit_args`."""
    config_path = tmp_path / ".bumpversion.cfg"
    config_path.write_text("[bumpversion]\ntag_message = None\ncommit_args = None\n", encoding="utf-8")

    result = read_ini_file(config_path)

    assert result["tag_message"] is None
    assert result["commit_args"] is None
