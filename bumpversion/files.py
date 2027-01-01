"""Methods for changing files."""

import os.path
import re
from copy import deepcopy
from difflib import context_diff
from pathlib import Path
from string import Formatter
from typing import Dict, List, MutableMapping, Optional, Tuple

from bumpversion.config import DEFAULTS as DEFAULT_CONFIG
from bumpversion.config.models import FileChange
from bumpversion.exceptions import VersionNotFoundError
from bumpversion.ui import get_indented_logger
from bumpversion.utils import get_nested_value, read_text_and_newline, set_nested_value
from bumpversion.versioning.models import Version, VersionComponentSpec
from bumpversion.versioning.version_config import VersionConfig

logger = get_indented_logger(__name__)

# An escape in a `re.sub` replacement. The first group is set for a back-reference, not for ex. `\n` or an octal.
REPLACEMENT_ESCAPE = re.compile(r"(\\g<[^>]*>|\\(?![1-7][0-7]{2})[1-9]\d?)|\\(?:0[0-7]{0,2}|[1-7][0-7]{2}|.)")


def references_version(pattern: str, prefix: str) -> bool:
    """Does the pattern contain a version field with the prefix (`current_` or `new_`), ex. `{current_major}`?"""
    return any(field and field.startswith(prefix) for _, field, _, _ in Formatter().parse(pattern))


def _replacement_to_patterns(replacement: str) -> List[str]:
    """
    Turn literal text of a regex replacement into patterns matching what `re.sub` writes for it.

    Args:
        replacement: Text of a `replace` pattern, without format fields

    Returns:
        The patterns, to be joined. Back-references match anything.
    """
    patterns = []
    end = 0
    for escape in REPLACEMENT_ESCAPE.finditer(replacement):
        patterns.append(re.escape(replacement[end : escape.start()]))
        # substituting into an empty string gives exactly the characters the escape stands for
        patterns.append("(?s:.*?)" if escape[1] else re.escape(re.sub(r"", escape[0], "")))
        end = escape.end()
    patterns.append(re.escape(replacement[end:]))
    return patterns


def contains_pattern(search: re.Pattern, contents: str) -> bool:
    """Does the search pattern match any part of the contents?"""
    if not search or not contents:
        return False

    for m in re.finditer(search, contents):
        line_no = contents.count("\n", 0, m.start(0)) + 1
        logger.info(
            "Found '%s' at line %s: %s",
            search.pattern,
            line_no,
            m.string[m.start() : m.end(0)],
        )
        return True
    return False


def log_changes(
    file_path: str,
    file_content_before: str,
    file_content_after: str,
    dry_run: bool = False,
) -> None:
    """
    Log the changes that would be made to the file.

    Args:
        file_path: The path to the file
        file_content_before: The file contents before the change
        file_content_after: The file contents after the change
        dry_run: True if this is a report-only job
    """
    if file_content_before != file_content_after:
        logger.info("%s file %s:", "Would change" if dry_run else "Changing", file_path)
        logger.indent()
        indent_str = logger.indent_str

        logger.info(
            f"\n{indent_str}".join(
                list(
                    context_diff(
                        file_content_before.splitlines(),
                        file_content_after.splitlines(),
                        fromfile=f"before {file_path}",
                        tofile=f"after {file_path}",
                        lineterm="",
                    )
                )
            ),
        )
        logger.dedent()
    else:
        logger.info("%s file %s", "Would not change" if dry_run else "Not changing", file_path)


class ConfiguredFile:
    """A file to modify in a configured way."""

    def __init__(
        self,
        file_change: FileChange,
        version_config: VersionConfig,
        search: Optional[str] = None,
        replace: Optional[str] = None,
    ) -> None:
        replacements = [replace, file_change.replace, version_config.replace]
        replacement = next((r for r in replacements if r is not None), "")
        self.file_change = FileChange(
            parse=file_change.parse or version_config.parse_regex.pattern,
            serialize=file_change.serialize or version_config.serialize_formats,
            search=search or file_change.search or version_config.search,
            replace=replacement,
            regex=file_change.regex or False,
            ignore_missing_version=file_change.ignore_missing_version or False,
            ignore_missing_file=file_change.ignore_missing_file or False,
            filename=file_change.filename,
            glob=file_change.glob,
            key_path=file_change.key_path,
            include_bumps=file_change.include_bumps,
            exclude_bumps=file_change.exclude_bumps,
        )
        self.version_config = VersionConfig(
            self.file_change.parse,
            self.file_change.serialize,
            self.file_change.search,
            self.file_change.replace,
            version_config.part_configs,
        )
        self._newlines: Optional[str] = None

    def get_file_contents(self) -> str:
        """
        Return the contents of the file.

        Returns:
            The contents of the file

        Raises:
            FileNotFoundError: if the file doesn't exist
        """
        if not os.path.exists(self.file_change.filename):
            raise FileNotFoundError(f"File not found: '{self.file_change.filename}'")  # pragma: no-coverage

        contents, self._newlines = read_text_and_newline(self.file_change.filename)
        return contents

    def write_file_contents(self, contents: str) -> None:
        """Write the contents of the file."""
        if self._newlines is None:
            _ = self.get_file_contents()

        with open(self.file_change.filename, "w", encoding="utf-8", newline=self._newlines) as f:
            f.write(contents)

    def _contains_change_pattern(
        self,
        search_expression: re.Pattern,
        raw_search_expression: str,
        version: Version,
        file_contents: Optional[str] = None,
    ) -> bool:
        """
        Does the file contain the change pattern?

        Args:
            search_expression: The compiled search expression
            raw_search_expression: The raw search expression
            version: The version to check, in case it's not the same as the original
            file_contents: The contents to search instead of the file on disk, ex. with changes not yet written

        Returns:
            True if the version number is in fact present.

        Raises:
            VersionNotFoundError: if the version number isn't present in this file.
        """
        if file_contents is None:
            file_contents = self.get_file_contents()
        if contains_pattern(search_expression, file_contents):
            return True

        # The `search` pattern did not match, but the original supplied
        # version number (representing the same version component values) might
        # match instead. This is probably the case if environment variables are used.

        # check whether `search` isn't customized
        search_pattern_is_default = self.file_change.search == DEFAULT_CONFIG["search"]

        if search_pattern_is_default and contains_pattern(re.compile(re.escape(version.original)), file_contents):
            # The original version is present, and we're not looking for something
            # more specific -> this is accepted as a match
            return True

        # version not found
        if self.file_change.ignore_missing_version:
            return False
        raise VersionNotFoundError(f"Did not find '{raw_search_expression}' in file: '{self.file_change.filename}'")

    def make_file_change(
        self,
        current_version: Version,
        new_version: Version,
        context: MutableMapping,
        dry_run: bool = False,
    ) -> None:
        """
        Make the change to this file and write it, unless this is a dry run.

        Prefer `modify_files()` for several files: it writes nothing unless every file could be changed.
        """
        file_content_after = self.get_changed_contents(current_version, new_version, context, dry_run=dry_run)
        if file_content_after is not None and not dry_run:
            self.write_file_contents(file_content_after)

    def get_changed_contents(
        self,
        current_version: Version,
        new_version: Version,
        context: MutableMapping,
        file_contents: Optional[str] = None,
        dry_run: bool = False,
    ) -> Optional[str]:
        """
        Return the contents of the file with the change made, without writing anything.

        Args:
            current_version: The current version
            new_version: The next version
            context: The context used for rendering the version
            file_contents: The contents to change instead of the file on disk, ex. with earlier changes not yet written
            dry_run: True if this is a report-only job (only changes the wording of the log)

        Returns:
            The changed contents, or None if the file or the version is missing and that is ignored.

        Raises:
            FileNotFoundError: if the file doesn't exist and missing files are not ignored
        """
        logger.info(
            "\n%sFile %s: replace `%s` with `%s`",
            logger.indent_str,
            self.file_change.filename,
            self.file_change.search,
            self.file_change.replace,
        )
        logger.indent()
        if self._is_ignored_missing_file():
            logger.info("File not found, but ignoring")
            logger.dedent()
            return None
        self._add_serialized_versions(current_version, new_version, context)

        search_for, raw_search_pattern = self.file_change.get_search_pattern(context)
        replace_with = self.version_config.replace.format(**context)

        if file_contents is None:
            file_contents = self.get_file_contents()
        if not self._contains_change_pattern(search_for, raw_search_pattern, current_version, file_contents):
            logger.dedent()
            return None

        file_content_before = file_contents

        replacement = replace_with if self.file_change.regex else lambda _: replace_with
        file_content_after = search_for.sub(replacement, file_content_before)

        if file_content_before == file_content_after and current_version.original:
            og_context = deepcopy(context)
            og_context["current_version"] = current_version.original
            search_for_og, _ = self.file_change.get_search_pattern(og_context)
            file_content_after = search_for_og.sub(replacement, file_content_before)

        log_changes(self.file_change.filename, file_content_before, file_content_after, dry_run)
        logger.dedent()
        return file_content_after

    def check_version(self, current_version: Version, context: MutableMapping) -> bool:
        """
        Verify that the file contains the current version, as the last bump would have left it.

        Nothing is changed. A `search` pattern containing the current version is rendered exactly as
        `make_file_change` renders it. A `search` without it (ex. `## Unreleased`) is consumed by the bump,
        so the `replace` pattern rendered with the current version is looked for instead.

        Args:
            current_version: The version expected in the file
            context: The context used for rendering the patterns

        Returns:
            True means verified: the pattern was found. False means the file could not be checked: the file or
            the version is missing and that is ignored, or neither pattern contains the version.

        Raises:
            FileNotFoundError: if the file doesn't exist and missing files are not ignored
            VersionNotFoundError: if the pattern isn't in the file and missing versions are not ignored
        """
        if self._is_ignored_missing_file():
            logger.info("File %s not found, but ignoring", self.file_change.filename)
            return False
        context = {**context}
        self._add_serialized_versions(current_version, None, context)
        if references_version(self.file_change.search, "current_"):
            search_for, raw_search_pattern = self.file_change.get_search_pattern(context)
        elif pattern := self._bumped_pattern(context):
            search_for, raw_search_pattern = pattern
        else:
            logger.info(
                "File %s: neither the search `%s` nor the replace `%s` contains the version, cannot check it",
                self.file_change.filename,
                self.file_change.search,
                self.file_change.replace,
            )
            return False
        return self._contains_change_pattern(search_for, raw_search_pattern, current_version)

    def is_skipped_by_some_bump(self) -> bool:
        """Do `include_bumps` or `exclude_bumps` make `bump` leave this file alone for some version part?"""
        included = self.file_change.include_bumps
        return any(
            part in self.file_change.exclude_bumps or (included is not None and part not in included)
            for part in self.version_config.part_configs
        )

    def _bumped_pattern(self, context: MutableMapping) -> Optional[Tuple[re.Pattern, str]]:
        """
        The `replace` pattern rendered with the current version as the new one.

        Other fields and, in a regex replacement, back-references match anything.

        Args:
            context: The context with the current version as `new_version`

        Returns:
            The compiled pattern and its readable form, or None if `replace` has no version field
            or has an escape that `re.sub` rejects.
        """
        replace = self.file_change.replace
        if not references_version(replace, "new_"):
            return None
        parts: List[str] = []
        readable: List[str] = []
        wildcards = {".*?", "(?s:.*?)"}
        for literal, field, spec, conversion in Formatter().parse(replace):
            readable.append(literal)
            if self.file_change.regex:
                try:
                    parts.extend(_replacement_to_patterns(literal))
                except re.error:
                    return None
            else:
                parts.append(re.escape(literal))
            if field is None:
                continue
            placeholder = f"{{{field}{'!' + conversion if conversion else ''}{':' + spec if spec else ''}}}"
            if field.startswith("new_"):
                rendered = placeholder.format(**context)
                parts.append(re.escape(rendered))
                readable.append(rendered)
            else:
                parts.append(".*?")  # ex. the date of the bump
                readable.append(placeholder)
        # A leading wildcard doesn't change what is found, but makes a failing search quadratic.
        while parts[0] in wildcards or not parts[0]:
            parts.pop(0)
        return re.compile("".join(parts), re.MULTILINE), "".join(readable)

    def _is_ignored_missing_file(self) -> bool:
        """
        Is the file missing, and allowed to be?

        Returns:
            True if the file is missing and that is ignored, False if it exists.

        Raises:
            FileNotFoundError: if the file doesn't exist and missing files are not ignored
        """
        if os.path.exists(self.file_change.filename):
            return False
        if self.file_change.ignore_missing_file:
            return True
        raise FileNotFoundError(f"File not found: '{self.file_change.filename}'")

    def _add_serialized_versions(
        self, current_version: Version, new_version: Optional[Version], context: MutableMapping
    ) -> None:
        """Set `current_version` and `new_version` in the context; without a new version, both are the current one."""
        context["current_version"] = self._get_serialized_version("current_version", current_version, context)
        if new_version:
            context["new_version"] = self._get_serialized_version("new_version", new_version, context)
        else:
            logger.debug("No new version, using current version as new version")
            context["new_version"] = context["current_version"]

    def _get_serialized_version(self, context_key: str, version: Version, context: MutableMapping) -> str:
        """Get the serialized version."""
        logger.debug("Serializing the %s", context_key.replace("_", " "))
        logger.indent()
        serialized_version = self.version_config.serialize(version, context)
        logger.dedent()
        return serialized_version

    def __str__(self) -> str:  # pragma: no-coverage
        return self.file_change.filename

    def __repr__(self) -> str:  # pragma: no-coverage
        return f"<bumpversion.ConfiguredFile:{self.file_change.filename}>"


def resolve_file_config(
    files: List[FileChange],
    version_config: VersionConfig,
    search: Optional[str] = None,
    replace: Optional[str] = None,
) -> List[ConfiguredFile]:
    """
    Resolve the files, searching and replacing values according to the FileConfig.

    Args:
        files: A list of file configurations
        version_config: How the version should be changed
        search: The search pattern to use instead of any configured search pattern
        replace: The replace pattern to use instead of any configured replace pattern

    Returns:
        A list of ConfiguredFiles
    """
    return [ConfiguredFile(file_cfg, version_config, search, replace) for file_cfg in files]


def modify_files(
    files: List[ConfiguredFile],
    current_version: Version,
    new_version: Version,
    context: MutableMapping,
    dry_run: bool = False,
) -> None:
    """
    Modify the files, searching and replacing values according to the FileConfig.

    Args:
        files: The list of configured files
        current_version: The current version
        new_version: The next version
        context: The context used for rendering the version
        dry_run: True if this should be a report-only job
    """
    # Every change is made in memory first, so that no file is written unless all of them can be changed.
    # Several changes to the same file apply one after another, each to the contents left by the previous one.
    pending_contents: Dict[str, str] = {}
    writers: Dict[str, ConfiguredFile] = {}
    for f in files:
        path = os.path.abspath(f.file_change.filename)
        changed = f.get_changed_contents(current_version, new_version, context, pending_contents.get(path), dry_run)
        if changed is not None:
            pending_contents[path] = changed
            writers[path] = f

    if dry_run:
        return

    # If a write fails, put back what was already written, so the files stay consistent.
    originals: List[Tuple[ConfiguredFile, str]] = []
    try:
        for path, f in writers.items():
            originals.append((f, f.get_file_contents()))
            f.write_file_contents(pending_contents[path])
    except OSError:
        for f, original in reversed(originals):
            try:
                f.write_file_contents(original)
            except OSError:
                logger.error("Could not restore '%s'; check its contents.", f.file_change.filename)
        raise


class FileUpdater:
    """A class to handle updating files."""

    def __init__(
        self,
        file_change: FileChange,
        version_config: VersionConfig,
        search: Optional[str] = None,
        replace: Optional[str] = None,
    ) -> None:
        self.file_change = FileChange(
            parse=file_change.parse or version_config.parse_regex.pattern,
            serialize=file_change.serialize or version_config.serialize_formats,
            search=search or file_change.search or version_config.search,
            replace=replace or file_change.replace or version_config.replace,
            regex=file_change.regex or False,
            ignore_missing_file=file_change.ignore_missing_file or False,
            ignore_missing_version=file_change.ignore_missing_version or False,
            filename=file_change.filename,
            glob=file_change.glob,
            key_path=file_change.key_path,
        )
        self.version_config = VersionConfig(
            self.file_change.parse,
            self.file_change.serialize,
            self.file_change.search,
            self.file_change.replace,
            version_config.part_configs,
        )
        self._newlines: Optional[str] = None

    def update_file(
        self,
        current_version: Version,
        new_version: Version,
        context: MutableMapping,
        dry_run: bool = False,
    ) -> None:
        """Update the files."""
        # TODO: Implement this
        pass


class DataFileUpdater:
    """A class to handle updating files."""

    def __init__(
        self,
        file_change: FileChange,
        version_part_configs: Dict[str, VersionComponentSpec],
    ) -> None:
        self.file_change = file_change
        self.version_config = VersionConfig(
            self.file_change.parse,
            self.file_change.serialize,
            self.file_change.search,
            self.file_change.replace,
            version_part_configs,
        )
        self.path = Path(self.file_change.filename)

    def update_file(
        self,
        current_version: Version,
        new_version: Version,
        context: MutableMapping,
        dry_run: bool = False,
    ) -> None:
        """Update the files."""
        new_context = deepcopy(context)
        new_context["current_version"] = self.version_config.serialize(current_version, context)
        new_context["new_version"] = self.version_config.serialize(new_version, context)
        search_for, raw_search_pattern = self.file_change.get_search_pattern(new_context)
        replace_with = self.file_change.replace.format(**new_context)
        if self.path.suffix == ".toml":
            try:
                self._update_toml_file(
                    search_for, raw_search_pattern, replace_with, new_context["new_version"], dry_run
                )
            except KeyError as e:
                if self.file_change.ignore_missing_file or self.file_change.ignore_missing_version:
                    pass
                else:
                    raise e

    def _update_toml_file(
        self,
        search_for: re.Pattern,
        raw_search_pattern: str,
        replace_with: str,
        new_version: str,
        dry_run: bool = False,
    ) -> None:
        """Update a TOML file."""
        import tomlkit

        contents, newline = read_text_and_newline(self.path)
        # tomlkit rejects a byte order mark, so set it aside and write it back.
        bom = "\ufeff" if contents.startswith("\ufeff") else ""
        toml_data = tomlkit.parse(contents[len(bom) :])
        value_before = get_nested_value(toml_data, self.file_change.key_path)

        # A `files` entry for this file may have written the new value already;
        # searching again would find the old version inside it (1.2 in 1.2.1).
        # `replace_with` still holds any regex backreferences, so compare the new version too.
        if value_before in (replace_with, new_version):
            return

        if not contains_pattern(search_for, value_before) and not self.file_change.ignore_missing_version:
            raise ValueError(
                f"Key '{self.file_change.key_path}' in {self.path} does not contain the correct contents: "
                f"{raw_search_pattern}"
            )

        replacement = replace_with if self.file_change.regex else lambda _: replace_with
        new_value = search_for.sub(replacement, value_before)
        log_changes(f"{self.path}:{self.file_change.key_path}", value_before, new_value, dry_run)

        if dry_run:
            return

        set_nested_value(toml_data, new_value, self.file_change.key_path)

        # Write the line endings the file already had, instead of the platform's default.
        with self.path.open("w", encoding="utf-8", newline=newline) as f:
            f.write(bom + tomlkit.dumps(toml_data))
