"""General utilities."""

from __future__ import annotations

import re
import string
import subprocess
from collections import Counter
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any, List, Optional, Tuple, Union

from bumpversion.exceptions import BumpVersionError
from bumpversion.ui import get_indented_logger

logger = get_indented_logger(__name__)


Pathlike = Union[str, Path]
"""A type alias for a path-like object."""


def extract_regex_flags(regex_pattern: str) -> Tuple[str, str]:
    """
    Extract the regex flags from the regex pattern.

    Args:
        regex_pattern: The pattern that might start with regex flags

    Returns:
        A tuple of the regex pattern without the flag string and regex flag string
    """
    flag_pattern = r"^(\(\?[aiLmsux]+\))"
    bits = re.split(flag_pattern, regex_pattern)
    return (regex_pattern, "") if len(bits) == 1 else (bits[2], bits[1])


def recursive_sort_dict(input_value: Any) -> Any:
    """Sort a dictionary recursively."""
    if not isinstance(input_value, dict):
        return input_value

    return {key: recursive_sort_dict(input_value[key]) for key in sorted(input_value.keys())}


def key_val_string(d: dict) -> str:
    """Render the dictionary as a comma-delimited key=value string."""
    return ", ".join(f"{k}={v}" for k, v in sorted(d.items()))


def labels_for_format(serialize_format: str) -> List[str]:
    """Return a list of labels for the given serialize_format."""
    return [item[1] for item in string.Formatter().parse(serialize_format) if item[1]]


def get_overrides(**kwargs) -> dict:
    """Return a dictionary containing only the overridden key-values."""
    return {key: val for key, val in kwargs.items() if val is not None}


def read_text_and_newline(path: Pathlike) -> Tuple[str, Optional[str]]:
    """
    Read a text file and detect the line ending to write it back with.

    Args:
        path: The file to read

    Returns:
        The contents with every line ending translated to a newline character, and the file's most common line
        ending (the first one found, if tied). The line ending is `None` if the file has none.
    """
    with open(path, encoding="utf-8", newline="") as f:
        contents = f.read()
    endings = Counter(re.findall(r"\r\n|\r|\n", contents))
    newline = endings.most_common(1)[0][0] if endings else None
    return re.sub(r"\r\n?", "\n", contents), newline


def get_nested_value(d: dict, path: str) -> Any:
    """
    Retrieves the value of a nested key in a dictionary based on the given path.

    Args:
        d: The dictionary to search.
        path: A string representing the path to the nested key, separated by periods.

    Returns:
        The value of the nested key.

    Raises:
        KeyError: If a key in the path does not exist.
        ValueError: If an element in the path is not a dictionary.
    """
    keys = path.split(".")
    current_element = d

    # Report the position in the path by index, so a key name repeated in the path
    # (e.g. `tool.docs.version.version`) is not located at its first occurrence.
    for i, key in enumerate(keys):
        if not isinstance(current_element, dict):
            raise ValueError(f"Element at '{'.'.join(keys[:i])}' is not a dictionary")

        if key not in current_element:
            raise KeyError(f"Key '{key}' not found at '{'.'.join(keys[:i])}'")

        current_element = current_element[key]

    return current_element


def set_nested_value(d: dict, value: Any, path: str) -> None:
    """
    Sets the value of a nested key in a dictionary based on the given path.

    Args:
        d: The dictionary to search.
        value: The value to set.
        path: A string representing the path to the nested key, separated by periods.

    Raises:
        ValueError: If an element in the path is not a dictionary.
        KeyError: If a key in the path does not exist.
    """
    keys = path.split(".")
    current_element = d

    # Walk to the parent of the last key by position, so a key name repeated in the path
    # (e.g. `tool.docs.version.version`) doesn't set the value at the earlier key.
    for i, key in enumerate(keys[:-1]):
        if key not in current_element:
            raise KeyError(f"Key '{key}' not found at '{'.'.join(keys[:i])}'")
        if not isinstance(current_element[key], dict):
            raise ValueError(f"Path '{'.'.join(keys[: i + 1])}' does not lead to a dictionary.")
        current_element = current_element[key]

    current_element[keys[-1]] = value


def format_and_raise_error(exc: Union[BaseException, subprocess.CalledProcessError]) -> None:
    """Format the error message from an exception and re-raise it as a BumpVersionError."""
    if isinstance(exc, subprocess.CalledProcessError):
        output = "\n".join([x for x in [exc.stdout, exc.stderr] if x])
        cmd = " ".join(exc.cmd)
        err_msg = f"Failed to run `{cmd}`: return code {exc.returncode}, output: {output}"
    else:  # pragma: no-coverage
        err_msg = f"Failed to run a command: {exc}"
    logger.exception(err_msg)
    raise BumpVersionError(err_msg) from exc


def run_command(command: list, env: Optional[dict] = None) -> CompletedProcess:
    """Run a shell command and return its output."""
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        command, text=True, check=True, capture_output=True, env=env, encoding="utf-8"
    )
    result.check_returncode()
    return result


def find_repo_root(start: Pathlike) -> Optional[Path]:
    """
    Return the nearest ancestor of `start` (inclusive) containing a `.git` or `.hg` entry.

    Args:
        start: The directory to start searching from.

    Returns:
        The repository root, or `None` if `start` is not inside a repository.
    """
    start = Path(start).resolve()
    return next(
        (d for d in (start, *start.parents) if (d / ".git").exists() or (d / ".hg").exists()),
        None,
    )


def is_subpath(parent: Pathlike, path: Pathlike) -> bool:
    """
    Determines if a given path is a subpath of a specified parent path.

    The function normalizes the inputs as Path objects and checks if the normalized path is
    within the normalized parent path. For relative paths, the function assumes the path
    could be within the parent and returns True.

    Args:
        parent: A Pathlike object representing the parent directory or path.
        path: A Pathlike object representing the path to check.

    Returns:
        True if the path is a subpath of the parent, or if it is a relative path; otherwise, False.
    """
    normalized_path = Path(path)
    if not normalized_path.is_absolute():
        return True

    try:
        # Resolve both paths to eliminate symlinks and relative components
        resolved_parent = Path(parent).resolve()
        resolved_path = normalized_path.resolve()

        # Check if resolved_path is relative to resolved_parent
        # This will raise ValueError if resolved_path is not under resolved_parent
        resolved_path.relative_to(resolved_parent)
        return True
    except (ValueError, OSError):
        # ValueError: path is not relative to parent
        # OSError: path resolution failed (e.g., doesn't exist)
        return False
