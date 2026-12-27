"""Verify that the project is consistent with its current version, without changing anything."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, List, MutableMapping, Optional, cast

from bumpversion.context import get_new_version_context
from bumpversion.exceptions import VersionNotFoundError
from bumpversion.files import resolve_file_config

if TYPE_CHECKING:  # pragma: no-coverage
    from bumpversion.config import Config
    from bumpversion.versioning.models import Version


@dataclass
class CheckResult:
    """The outcome of a check."""

    problems: List[str] = field(default_factory=list)
    """What is inconsistent with the current version. Empty if the project is consistent."""

    unchecked_files: List[str] = field(default_factory=list)
    """
    Files that could not be checked: missing (and ignored), their patterns don't contain the version, or the version
    is missing and that is ignored or explained by their bump filters.
    """


def do_check(config: "Config", release_tag: Optional[str] = None) -> CheckResult:
    """
    Check that the project is consistent with the current version.

    Args:
        config: The configuration to use
        release_tag: If given, the tag being released, which must match `tag_name` rendered with the current version

    Returns:
        The problems found and the files that could not be checked.
    """
    # parse raises instead of returning None
    version = cast("Version", config.version_config.parse(config.current_version, raise_error=True))
    ctx = get_new_version_context(config, version, version)

    result = check_files(config, version, ctx)
    if problem := check_pep621_version(config):
        result.problems.append(problem)
    if release_tag is not None and (problem := check_release_tag(config, ctx, release_tag)):
        result.problems.append(problem)
    return result


def check_files(config: "Config", version: "Version", ctx: MutableMapping) -> CheckResult:
    """
    Check that every configured file contains the current version, as the last bump would have left it.

    Args:
        config: The configuration to use
        version: The current version
        ctx: The context used for rendering the patterns

    Returns:
        The files that do not contain the version, and those that could not be checked.
    """
    result = CheckResult()
    for configured_file in resolve_file_config(config.files_to_modify, config.version_config):
        try:
            if not configured_file.check_version(version, ctx):
                result.unchecked_files.append(configured_file.file_change.filename)
        except FileNotFoundError as e:
            result.problems.append(str(e))
        except VersionNotFoundError as e:
            # which part was bumped last is unknown, so the file may rightly have been left alone
            if configured_file.is_skipped_by_some_bump():
                result.unchecked_files.append(configured_file.file_change.filename)
            else:
                result.problems.append(str(e))
    return result


def check_pep621_version(config: "Config") -> Optional[str]:
    """
    Check that the PEP 621 `project.version`, which `bump` keeps in sync, matches the current version.

    Args:
        config: The configuration to use

    Returns:
        The problem found, or None.
    """
    if config.pep621_info is None or config.pep621_info.version in (None, config.current_version):
        return None
    return (
        f"PEP 621 `project.version` is '{config.pep621_info.version}', "
        f"but `current_version` is '{config.current_version}'"
    )


def check_release_tag(config: "Config", ctx: MutableMapping, release_tag: str) -> Optional[str]:
    """
    Check that the tag being released is `tag_name` rendered with the current version, as `bump --tag` creates it.

    Args:
        config: The configuration to use
        ctx: The context with the current version as the new one, from `get_new_version_context`
        release_tag: The tag being released

    Returns:
        The problem found, or None.
    """
    expected_tag = config.tag_name.format(**ctx)
    if release_tag == expected_tag:
        return None
    return (
        f"The release tag '{release_tag}' does not match the current version '{config.current_version}': "
        f"expected '{expected_tag}'"
    )
