"""The ``check`` CLI subcommand implementation."""

from typing import Optional

import rich_click as click

from bumpversion import cli_options
from bumpversion.check import do_check
from bumpversion.commands.common import setup_and_get_configuration
from bumpversion.ui import print_info, print_warning
from bumpversion.utils import get_overrides


@click.command()
@cli_options.config_file_option
@cli_options.verbose_option
@cli_options.current_version_option
@click.option(
    "--release-tag",
    metavar="TAG",
    required=False,
    envvar="BUMPVERSION_RELEASE_TAG",
    help="The tag being released. Fail unless it matches `tag_name` rendered with the current version.",
)
@click.pass_context
def check(
    ctx: click.Context,
    config_file: Optional[str],
    verbose: int,
    current_version: Optional[str],
    release_tag: Optional[str],
) -> None:
    """
    Check that every configured file contains the current version.

    Nothing is changed. Exits with a non-zero status when a file does not contain the version
    as the last bump would have left it, or when `--release-tag` does not match it.

    Useful in CI/CD to block a release whose files were not bumped, ex.
    `bump-my-version check --release-tag "$GITHUB_REF_NAME"`.
    """
    config, _ = setup_and_get_configuration(config_file, verbose, **get_overrides(current_version=current_version))
    result = do_check(config, release_tag)

    if result.unchecked_files:
        print_warning(
            f"Not checked (missing and ignored, or no version in the patterns, see -v): "
            f"{', '.join(result.unchecked_files)}"
        )
    if result.problems:
        for problem in result.problems:
            click.secho(problem, fg="red", err=True)
        ctx.exit(1)

    print_info(f"Version {config.current_version} is consistent across the checked files.")
