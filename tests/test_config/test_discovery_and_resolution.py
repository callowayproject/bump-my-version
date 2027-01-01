"""Tests for config discovery through parent directories and file path resolution."""

import re
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from wcmatch import glob

from bumpversion import cli
from bumpversion.config import get_configuration
from bumpversion.config.files import find_config_file
from bumpversion.config.files_legacy import update_ini_config_file
from bumpversion.exceptions import ConfigurationError
from bumpversion.utils import find_repo_root
from tests.conftest import inside_dir

CFG = '[tool.bumpversion]\ncurrent_version = "1.0.0"\n'


def make_repo(root: Path, marker: str = ".git") -> Path:
    """Create a fake repo with a nested working directory."""
    (root / marker).mkdir(parents=True)
    sub = root / "pkg" / "sub"
    sub.mkdir(parents=True)
    return sub


class TestFindRepoRoot:
    """Tests for find_repo_root."""

    @pytest.mark.parametrize("marker", [".git", ".hg"])
    def test_finds_root_from_subdir(self, tmp_path: Path, marker: str) -> None:
        """Finds root from subdir."""
        sub = make_repo(tmp_path, marker)
        assert find_repo_root(sub) == tmp_path

    def test_git_worktree_file_marker(self, tmp_path: Path) -> None:
        """Git worktree file marker."""
        (tmp_path / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        assert find_repo_root(tmp_path) == tmp_path

    def test_none_outside_repo(self, tmp_path: Path) -> None:
        """None outside repo."""
        assert find_repo_root(tmp_path) is None


class TestFindConfigInParents:
    """Tests for config discovery through parent directories."""

    def test_found_in_repo_root_from_subdir(self, tmp_path: Path) -> None:
        """Found in repo root from subdir."""
        sub = make_repo(tmp_path)
        (tmp_path / ".bumpversion.toml").write_text(CFG, encoding="utf-8")
        with inside_dir(sub):
            assert find_config_file() == tmp_path / ".bumpversion.toml"

    def test_nearest_directory_wins(self, tmp_path: Path) -> None:
        """Nearest directory wins."""
        sub = make_repo(tmp_path)
        (tmp_path / ".bumpversion.toml").write_text(CFG, encoding="utf-8")
        (sub.parent / "pyproject.toml").write_text(CFG, encoding="utf-8")
        with inside_dir(sub):
            assert find_config_file() == sub.parent / "pyproject.toml"

    def test_does_not_search_above_repo_root(self, tmp_path: Path) -> None:
        """Does not search above repo root."""
        repo = tmp_path / "repo"
        sub = make_repo(repo)
        (tmp_path / ".bumpversion.toml").write_text(CFG, encoding="utf-8")
        with inside_dir(sub):
            assert find_config_file() is None

    def test_no_parent_search_outside_repo(self, tmp_path: Path) -> None:
        """No parent search outside repo."""
        child = tmp_path / "child"
        child.mkdir()
        (tmp_path / ".bumpversion.toml").write_text(CFG, encoding="utf-8")
        with inside_dir(child):
            assert find_config_file() is None


class TestFileResolution:
    """Tests for resolving file paths relative to the config directory."""

    def _config(self, root: Path, files_toml: str) -> Path:
        """Write a config file containing the given files TOML."""
        cfg = root / ".bumpversion.toml"
        cfg.write_text(CFG + files_toml, encoding="utf-8")
        return cfg

    def test_relative_filename_resolved_from_config_dir(self, tmp_path: Path) -> None:
        """Relative filename resolved from config dir."""
        sub = make_repo(tmp_path)
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "pkg/__init__.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert Path(conf.files[0].filename) == tmp_path / "pkg" / "__init__.py"

    def test_relative_filename_unchanged_when_cwd_is_config_dir(self, tmp_path: Path) -> None:
        """Relative filename unchanged when cwd is config dir."""
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "a.py"\n')
        with inside_dir(tmp_path):
            conf = get_configuration(cfg)
        assert conf.files[0].filename == "a.py"

    def test_absolute_filename_used_as_is(self, tmp_path: Path) -> None:
        """Absolute filename used as is."""
        sub = make_repo(tmp_path)
        absolute = tmp_path / "elsewhere.py"
        cfg = self._config(tmp_path, f'[[tool.bumpversion.files]]\nfilename = "{absolute.as_posix()}"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert conf.files[0].filename == absolute.as_posix()

    def test_relative_glob_and_exclude_resolved_from_config_dir(self, tmp_path: Path) -> None:
        """Relative glob and exclude resolved from config dir."""
        sub = make_repo(tmp_path)
        (tmp_path / "pkg" / "a.py").write_text("1.0.0", encoding="utf-8")
        (tmp_path / "pkg" / "skip.py").write_text("1.0.0", encoding="utf-8")
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nglob = "pkg/*.py"\nglob_exclude = ["pkg/skip.py"]\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
            assert list(conf.resolved_filemap) == [str(tmp_path / "pkg" / "a.py")]

    def test_repo_root_placeholder(self, tmp_path: Path) -> None:
        """Repo root placeholder."""
        sub = make_repo(tmp_path)
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "{repo_root}/lib/__init__.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert Path(conf.files[0].filename) == tmp_path / "lib" / "__init__.py"

    def test_repo_root_placeholder_in_glob(self, tmp_path: Path) -> None:
        """Repo root placeholder in glob."""
        sub = make_repo(tmp_path)
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nglob = "{repo_root}/lib/*.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert conf.files[0].glob == f"{glob.escape(tmp_path.as_posix())}/lib/*.py"

    def test_repo_root_placeholder_outside_repo_errors(self, tmp_path: Path) -> None:
        """Repo root placeholder outside repo errors."""
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "{repo_root}/a.py"\n')
        with inside_dir(tmp_path), pytest.raises(ConfigurationError, match="repo_root"):
            get_configuration(cfg)


class TestCliPathsAndGaps:
    """Tests for CLI path handling and edge cases in path resolution."""

    def _config(self, root: Path, files_toml: str) -> Path:
        """Write a config file containing the given files TOML."""
        cfg = root / ".bumpversion.toml"
        cfg.write_text(CFG + files_toml, encoding="utf-8")
        return cfg

    def test_cli_relative_path_matches_configured_absolute(self, tmp_path: Path) -> None:
        """Cli relative path matches configured absolute."""
        sub = make_repo(tmp_path)
        (tmp_path / "pkg" / "a.py").write_text("1.0.0", encoding="utf-8")
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "pkg/a.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
            conf.excluded_paths = list(conf.resolved_filemap)
            conf.add_files(["../a.py"])
            conf.included_paths = ["../a.py"]
            names = {f.filename for f in conf.files_to_modify}
        # the CLI spelling of an already-configured file is not added again
        assert names == {(tmp_path / "pkg" / "a.py").as_posix()}

    def test_adding_cli_files_keeps_configured_order(self, tmp_path: Path) -> None:
        """Adding CLI files keeps the configured order, so chained changes to one file still chain."""
        # Arrange: several changes to the same file, each searching for what the previous one wrote
        searches = [f"step-{index} {{current_version}}" for index in range(8)]
        files_toml = "".join(
            f'[[tool.bumpversion.files]]\nfilename = "CHANGELOG.md"\nsearch = "{search}"\n' for search in searches
        )
        cfg = self._config(tmp_path, files_toml)

        # Act
        with inside_dir(tmp_path):
            conf = get_configuration(cfg)
            conf.add_files(["extra.txt", "extra.txt"])

        # Assert: configured entries stay in order and the CLI file is added once, at the end
        assert [file_cfg.search for file_cfg in conf.files] == [*searches, "{current_version}"]
        assert [file_cfg.filename for file_cfg in conf.files_to_modify] == ["CHANGELOG.md"] * 8 + ["extra.txt"]

    def test_bang_filename_is_not_treated_as_negation(self, tmp_path: Path) -> None:
        """Bang filename is not treated as negation."""
        sub = make_repo(tmp_path)
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "!weird.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert conf.files[0].filename == (tmp_path / "!weird.py").as_posix()

    def test_cli_path_not_matching_stays_excluded(self, tmp_path: Path) -> None:
        """Cli path not matching stays excluded."""
        sub = make_repo(tmp_path)
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nfilename = "pkg/a.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
            conf.excluded_paths = list(conf.resolved_filemap)
            conf.add_files(["other.py"])
            conf.included_paths = ["other.py"]
            assert [f.filename for f in conf.files_to_modify] == ["other.py"]

    def test_symlinked_cwd(self, tmp_path: Path) -> None:
        """Symlinked cwd."""
        real = tmp_path / "real"
        make_repo(real)
        link = tmp_path / "link"
        link.symlink_to(real)
        cfg = self._config(real, '[[tool.bumpversion.files]]\nfilename = "pkg/a.py"\n')
        with inside_dir(link / "pkg" / "sub"):
            conf = get_configuration(link / ".bumpversion.toml")
            assert find_config_file() == cfg.resolve()
            conf.excluded_paths = list(conf.resolved_filemap)
            conf.add_files(["../a.py"])
            conf.included_paths = ["../a.py"]
            assert [f.filename for f in conf.files_to_modify] == [(real.resolve() / "pkg" / "a.py").as_posix()]

    def test_symlinked_config_file(self, tmp_path: Path) -> None:
        """Symlinked config file."""
        real = tmp_path / "real"
        sub = make_repo(real)
        cfg = self._config(real, '[[tool.bumpversion.files]]\nfilename = "pkg/a.py"\n')
        link = tmp_path / "elsewhere.toml"
        link.symlink_to(cfg)
        with inside_dir(sub):
            conf = get_configuration(link)
        # relative names are anchored at the real config's directory
        assert conf.files[0].filename == (real.resolve() / "pkg" / "a.py").as_posix()

    def test_ini_config_found_in_parent(self, tmp_path: Path) -> None:
        """Ini config found in parent."""
        sub = make_repo(tmp_path)
        cfg = tmp_path / ".bumpversion.cfg"
        cfg.write_text("[bumpversion]\ncurrent_version = 1.0.0\n\n[bumpversion:file:pkg/a.py]\n", encoding="utf-8")
        with inside_dir(sub):
            assert find_config_file() == cfg
            conf = get_configuration(cfg)
            assert conf.files[0].filename == (tmp_path / "pkg" / "a.py").as_posix()
            update_ini_config_file(cfg, "1.0.0", "1.0.1")
        assert "current_version = 1.0.1" in cfg.read_text(encoding="utf-8")

    def test_glob_exclude_negation_keeps_prefix(self, tmp_path: Path) -> None:
        """Glob exclude negation keeps prefix."""
        sub = make_repo(tmp_path)
        cfg = self._config(tmp_path, '[[tool.bumpversion.files]]\nglob = "pkg/*.py"\nglob_exclude = ["!pkg/a.py"]\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert conf.files[0].glob_exclude == (f"!{glob.escape(tmp_path.as_posix())}/pkg/a.py",)

    @pytest.mark.skipif(sys.platform == "win32", reason="'|' is not a valid Windows path character")
    def test_pipe_in_repo_path_does_not_split_glob(self, tmp_path: Path) -> None:
        """Pipe in repo path does not split glob."""
        root = tmp_path / "a|b"
        sub = make_repo(root)
        (root / "pkg" / "x.py").write_text("1.0.0", encoding="utf-8")
        cfg = self._config(root, '[[tool.bumpversion.files]]\nglob = "pkg/*.py"\n')
        with inside_dir(sub):
            conf = get_configuration(cfg)
            assert list(conf.resolved_filemap) == [str(root / "pkg" / "x.py")]

    @pytest.mark.parametrize("entry", ["files = [1, 'x']", "files = [[]]"])
    def test_non_mapping_files_entries_rejected(self, tmp_path: Path, entry: str) -> None:
        """Non mapping files entries rejected."""
        cfg = tmp_path / ".bumpversion.toml"
        cfg.write_text(CFG.replace("[tool.bumpversion]\n", "[tool.bumpversion]\n" + entry + "\n"), encoding="utf-8")
        with inside_dir(tmp_path), pytest.raises(ConfigurationError, match="files"):
            get_configuration(cfg)

    @pytest.mark.parametrize("line", ["filename = 1", "glob = 1", "glob = ['a']"])
    def test_non_string_filename_or_glob_rejected(self, tmp_path: Path, line: str) -> None:
        """Non string filename or glob rejected."""
        cfg = tmp_path / ".bumpversion.toml"
        cfg.write_text(CFG + f"[[tool.bumpversion.files]]\n{line}\n", encoding="utf-8")
        with inside_dir(tmp_path), pytest.raises(ConfigurationError, match="Invalid configuration"):
            get_configuration(cfg)

    def test_windows_and_posix_absolute_paths_not_rebased(self, tmp_path: Path) -> None:
        """Windows and posix absolute paths not rebased."""
        sub = make_repo(tmp_path)
        cfg = self._config(
            tmp_path,
            '[[tool.bumpversion.files]]\nfilename = "/abs/a.py"\n'
            '[[tool.bumpversion.files]]\nfilename = "C:\\\\abs\\\\b.py"\n',
        )
        with inside_dir(sub):
            conf = get_configuration(cfg)
        assert [f.filename for f in conf.files] == ["/abs/a.py", "C:\\abs\\b.py"]


PARTS = "[tool.bumpversion.parts]\n"
FILES = "[[tool.bumpversion.files]]\n"
BAD_CONFIGS = [
    pytest.param(CFG + FILES + "filename = 1\n", "files.0.filename", id="file"),
    pytest.param(CFG + (FILES + 'filename = "a"\n') * 2 + FILES + "filename = 1\n", "files.2.filename", id="3rd-file"),
    pytest.param(CFG + "search = 1\n" + FILES + 'filename = "a"\n', ": search:", id="inherited-by-file"),
    pytest.param(CFG + PARTS + 'patch.first_value = ["x"]\n', "parts.patch.first_value", id="part"),
    pytest.param(CFG + PARTS + 'minor.independent = "x"\n', "parts.minor.independent", id="bool"),
    pytest.param(
        CFG + PARTS + 'patch = {values = ["a", "b"], first_value = "q"}\n', "parts.patch", id="value-not-in-values"
    ),
    pytest.param('[tool.bumpversion]\ncurrent_version = ["1.0.0"]\n', "current_version", id="core"),
    pytest.param(
        CFG + FILES + 'glob = "*.py"\nglob_exclude = [1]\n', "files.0.glob_exclude.0", id="glob-exclude-int"
    ),
    pytest.param(CFG + PARTS + 'patch.calver_format = "{nope}"\n', "parts.patch", id="calver-unknown-name"),
    pytest.param(CFG + PARTS + 'patch.calver_format = "{}"\n', "parts.patch", id="calver-positional"),
    pytest.param(CFG + PARTS + "patch = 1\n", "parts.patch", id="part-not-table"),
    pytest.param(CFG + 'parts = "patch"\n', "'parts'", id="parts-string"),
    pytest.param(CFG + "parts = 1\n", "'parts'", id="parts-int"),
    pytest.param(CFG + "files = 1\n", "'files'", id="files-int"),
    pytest.param(CFG + "parse = 1\n", "'parse'", id="parse-int"),
]


class TestInvalidConfiguration:
    """Bad configuration input is reported as a `ConfigurationError`, never a traceback."""

    def _config(self, root: Path, content: str) -> Path:
        """Write a config file with the given content."""
        cfg = root / ".bumpversion.toml"
        cfg.write_text(content, encoding="utf-8")
        return cfg

    @pytest.mark.parametrize(("content", "location"), BAD_CONFIGS)
    def test_error_names_the_failing_setting(self, tmp_path: Path, content: str, location: str) -> None:
        """The error says where the bad value is."""
        cfg = self._config(tmp_path, content)
        with inside_dir(tmp_path), pytest.raises(ConfigurationError, match=re.escape(location)):
            get_configuration(cfg)

    @pytest.mark.parametrize(("content", "location"), BAD_CONFIGS)
    def test_cli_exits_without_a_traceback(
        self, tmp_path: Path, runner: CliRunner, content: str, location: str
    ) -> None:
        """The CLI exits with a usage error instead of crashing."""
        cfg = self._config(tmp_path, content)
        with inside_dir(tmp_path):
            result = runner.invoke(cli.cli, ["show", "current_version", "--config-file", str(cfg)])
        assert result.exit_code == 2
        assert "Traceback" not in result.output

    def test_union_value_is_reported_once(self, tmp_path: Path) -> None:
        """A bad `first_value` yields one message, not one per accepted type."""
        cfg = self._config(tmp_path, CFG + PARTS + 'patch.first_value = ["x"]\n')
        with inside_dir(tmp_path), pytest.raises(ConfigurationError) as exc_info:
            get_configuration(cfg)
        assert exc_info.value.message.count("first_value") == 1

    def test_unparsable_environment_variable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """An environment variable that can't be parsed is a configuration error."""
        monkeypatch.setenv("BUMPVERSION_INCLUDED_PATHS", "abc")
        cfg = self._config(tmp_path, CFG)
        with inside_dir(tmp_path), pytest.raises(ConfigurationError, match="included_paths"):
            get_configuration(cfg)

    def test_non_utf8_config_file(self, tmp_path: Path) -> None:
        """A config file that isn't UTF-8 is a configuration error."""
        cfg = tmp_path / ".bumpversion.toml"
        cfg.write_bytes(CFG.encode() + b"# \xff\n")
        with inside_dir(tmp_path), pytest.raises(ConfigurationError, match="Unable to parse"):
            get_configuration(cfg)

    def test_non_utf8_config_file_is_still_discovered(self, tmp_path: Path) -> None:
        """Discovery doesn't crash on a non-UTF-8 candidate; reading it reports the problem."""
        cfg = tmp_path / ".bumpversion.toml"
        cfg.write_bytes(CFG.encode() + b"# \xff\n")
        with inside_dir(tmp_path):
            assert find_config_file() == Path.cwd() / cfg.name

    @pytest.mark.parametrize("line", ['parts = ""', "parts = []", 'files = ""', "files = {}", "files = []"])
    def test_empty_parts_and_files_accepted(self, tmp_path: Path, line: str) -> None:
        """Empty `parts` and `files` load as before."""
        cfg = self._config(tmp_path, CFG + line + "\n")
        with inside_dir(tmp_path):
            assert get_configuration(cfg).files == []
