"""Configuration files saved with a UTF-8 byte order mark, as some Windows editors do."""

from pathlib import Path

import pytest

from bumpversion import cli
from tests.conftest import inside_dir


@pytest.mark.parametrize(
    ["filename", "config"],
    [
        ("pyproject.toml", '[tool.bumpversion]\ncurrent_version = "1.0.0"\n'),
        (".bumpversion.toml", '[tool.bumpversion]\ncurrent_version = "1.0.0"\n'),
        (".bumpversion.cfg", "[bumpversion]\ncurrent_version = 1.0.0\n"),
    ],
)
def test_bump_keeps_byte_order_mark(tmp_path: Path, runner, filename: str, config: str):
    """A bump keeps the byte order mark of the configuration file."""
    path = tmp_path / filename
    path.write_text(config, encoding="utf-8-sig")

    with inside_dir(tmp_path):
        result = runner.invoke(cli.cli, ["bump", "patch"])

    assert result.exit_code == 0, result.output
    assert path.read_text(encoding="utf-8") == "\ufeff" + config.replace("1.0.0", "1.0.1")
