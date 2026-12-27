"""Configuration management."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from pydantic import ValidationError
from pydantic_settings import SettingsError

from bumpversion.config.files import get_pep621_info, read_config_file
from bumpversion.config.models import Config
from bumpversion.exceptions import ConfigurationError
from bumpversion.ui import get_indented_logger

if TYPE_CHECKING:  # pragma: no-coverage
    from bumpversion.utils import Pathlike

logger = get_indented_logger(__name__)

DEFAULTS = {
    "current_version": None,
    "parse": r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)",
    "serialize": ("{major}.{minor}.{patch}",),
    "search": "{current_version}",
    "replace": "{new_version}",
    "regex": False,
    "ignore_missing_version": False,
    "ignore_missing_files": False,
    "tag": False,
    "push_tag": False,
    "sign_tags": False,
    "tag_name": "v{new_version}",
    "tag_message": "Bump version: {current_version} → {new_version}",
    "allow_dirty": False,
    "allow_dirty_files": [],
    "commit": False,
    "message": "Bump version: {current_version} → {new_version}",
    "moveable_tags": [],
    "commit_args": None,
    "pep621_info": None,
    "scm_info": None,
    "parts": {},
    "files": [],
    "setup_hooks": [],
    "pre_commit_hooks": [],
    "post_commit_hooks": [],
    "allow_shell_hooks": False,
}


def set_config_defaults(parsed_config: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """Apply the defaults to the parsed config."""
    config_dict = DEFAULTS.copy()

    # We want to strip out unrecognized key-values to avoid inadvertent issues
    config_dict.update({key: val for key, val in parsed_config.items() if key in DEFAULTS.keys()})

    allowed_overrides = set(DEFAULTS.keys())
    config_dict.update({key: val for key, val in overrides.items() if key in allowed_overrides})

    return config_dict


def get_configuration(config_file: Optional[Pathlike] = None, **overrides: Any) -> Config:
    """
    Return the configuration based on any configuration files and overrides.

    Args:
        config_file: An explicit configuration file to use, otherwise search for one
        **overrides: Specific configuration key-values to override in the configuration

    Returns:
        The configuration

    Raises:
        ConfigurationError: If the configuration can't be read or is invalid, or the current version
            can't be determined.
    """
    from bumpversion.config.utils import (
        format_validation_error,
        get_all_file_configs,
        get_all_part_configs,
        resolve_file_paths,
    )
    from bumpversion.scm.models import SCMConfig, SCMInfo

    logger.info("Reading configuration")
    logger.indent()

    parsed_config = read_config_file(config_file) if config_file else {}
    config_dict = set_config_defaults(parsed_config, **overrides)

    try:
        # Set any missing version components
        config_dict["parts"] = get_all_part_configs(config_dict)

        # Set any missing file configuration
        config_dict["files"] = get_all_file_configs(config_dict)
        resolve_file_paths(config_dict["files"], config_file)

        # Resolve the SCMInfo class for Pydantic's BaseSettings
        Config.model_rebuild()
        config = Config(**config_dict)  # type: ignore[arg-type]
    except ValidationError as exc:
        msg = f"Invalid configuration: {format_validation_error(exc)}"
        raise ConfigurationError(msg) from exc
    except SettingsError as exc:  # an unparsable BUMPVERSION_* environment variable
        raise ConfigurationError(f"Invalid configuration: {exc}") from exc

    # Get the PEP 621 project.version key from pyproject.toml, if possible
    config.pep621_info = get_pep621_info(config_file)
    logger.debug("config.pep621_info = %r", config.pep621_info)

    # Get the information about the SCM
    scm_info = SCMInfo(SCMConfig.from_config(config))
    config.scm_info = scm_info

    # Update and verify the current_version
    config.current_version = check_current_version(config)

    logger.dedent()

    return config


def _is_behind(config: Config, current_version: str, tagged_version: str) -> bool:
    """
    Return `True` only when `current_version` is provably older than `tagged_version`.

    Returns `False` when either version can't be parsed or compared using the configured version parts.
    """
    version_config = config.version_config
    current = version_config.parse(current_version)
    tagged = version_config.parse(tagged_version)
    if current is None or tagged is None:
        return False

    def sort_key(version: Any, name: str) -> int:
        component = version[name]
        values = getattr(component.func, "_values", None)
        return values.index(component.value) if values else int(component.value)

    try:
        for name in version_config.order:
            current_key, tagged_key = sort_key(current, name), sort_key(tagged, name)
            if current_key != tagged_key:
                return current_key < tagged_key
    except (ValueError, TypeError, KeyError):
        return False
    return False


def check_current_version(config: Config) -> str:
    """
    Returns the current version.

    If the current version is not specified in the config file, command line or env variable,
    it attempts to retrieve it via a tag.

    Args:
        config: The current configuration dictionary.

    Returns:
        The version number

    Raises:
        ConfigurationError: If it can't find the current version
    """
    current_version = config.current_version
    pep621_info = config.pep621_info
    scm_info = config.scm_info

    if current_version is None and pep621_info is not None and pep621_info.version:
        return pep621_info.version
    elif current_version is None and scm_info.current_version:
        return scm_info.current_version
    elif current_version and scm_info.current_version and current_version != scm_info.current_version:
        # A version behind the last tag is suspicious. Ahead of it is normal during development.
        log = logger.warning if _is_behind(config, current_version, scm_info.current_version) else logger.debug
        log(
            "Specified version (%s) does not match last tagged version (%s)",
            current_version,
            scm_info.current_version,
        )
        return current_version
    elif current_version:
        return current_version

    raise ConfigurationError("Unable to determine the current version.")
