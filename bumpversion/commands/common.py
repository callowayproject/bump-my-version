"""Setup shared by the CLI subcommands."""

from typing import TYPE_CHECKING, Any, Optional, Tuple

from bumpversion import __version__
from bumpversion.config import get_configuration
from bumpversion.config.files import find_config_file
from bumpversion.ui import get_indented_logger, setup_logging

if TYPE_CHECKING:  # pragma: no-coverage
    from pathlib import Path

    from bumpversion.config import Config

logger = get_indented_logger(__name__)


def setup_and_get_configuration(
    config_file: Optional[str], verbose: int, **overrides: Any
) -> Tuple["Config", Optional["Path"]]:
    """
    Set up logging, then find and read the configuration.

    Args:
        config_file: The configuration file given on the command line, if any
        verbose: The verbosity level
        **overrides: Configuration values given on the command line

    Returns:
        The configuration, and the configuration file found (None if there is none).
    """
    setup_logging(verbose)
    logger.info("Starting BumpVersion %s", __version__)
    found_config_file = find_config_file(config_file)
    return get_configuration(found_config_file, **overrides), found_config_file
