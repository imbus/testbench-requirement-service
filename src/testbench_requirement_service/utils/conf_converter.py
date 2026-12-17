import re
from pathlib import Path
from typing import Any, NamedTuple

import click
import tomli_w
from pydantic import AliasChoices, BaseModel, ValidationError

from testbench_requirement_service.models.config import RequirementServiceConfig
from testbench_requirement_service.readers.excel.config import (
    LEGACY_COMPOSITE_KEY_PATTERNS,
    ExcelRequirementReaderConfig,
)
from testbench_requirement_service.readers.jira.config import (
    AUTH_OAUTH2_3LO,
    JiraRequirementReaderConfig,
)
from testbench_requirement_service.readers.jira.jira_oauth import (
    has_cached_refresh_token,
    seed_oauth2_refresh_token,
)
from testbench_requirement_service.utils.auth import create_credentials
from testbench_requirement_service.utils.config import CONFIG_PREFIX, read_legacy_text
from testbench_requirement_service.utils.config_wizard import (
    merge_with_defaults,
    run_jira_oauth_wizard,
    setup_authentication,
    store_credentials_in_env,
)
from testbench_requirement_service.utils.dependencies import check_reader_dependencies
from testbench_requirement_service.utils.wizard import (
    SCHEMA_KEYS,
    get_field_extra,
    prompt_model_fields,
)

EXCEL_READER_CLASS = "testbench_requirement_service.readers.ExcelRequirementReader"
JIRA_READER_CLASS = "testbench_requirement_service.readers.JiraRequirementReader"

#: Which legacy wrapper format each file extension stands for.
LEGACY_SOURCE_TYPES: dict[str, str] = {".conf": "jira", ".properties": "excel"}


#: Legacy `.properties` settings whose value may spell a tab as the escape `\t`.
PROPERTIES_SEPARATOR_KEYS = ("columnSeparator", "arrayValueSeparator")


class ConfConversionError(Exception):
    """Exception raised for errors in the configuration conversion process."""


AUTH_TYPE_FIELD = "auth_type"
SERVER_URL_FIELD = "server_url"

CONF_FIELD_KEYS: dict[str, tuple[str, ...]] = {
    SERVER_URL_FIELD: ("url",),
    "baseline_field": ("baseline",),
    "baseline_jql": ("baseline_jql",),
    "current_baseline_jql": ("current_baseline_jql",),
    "owner_field": ("owner",),
}

CONF_DEFAULT_KEYS: dict[str, tuple[str, ...]] = {
    SERVER_URL_FIELD: CONF_FIELD_KEYS[SERVER_URL_FIELD],
    "username": ("jira.username", "jira.user", "jira.login"),
}

RENDERED_FIELDS_FIELD = "rendered_fields"

#: The legacy .conf switch that asked for the Jira description as rendered HTML.
RENDER_DESCRIPTION_KEY = "render_description"

#: The entry it becomes in `rendered_fields`.
DESCRIPTION_FIELD = "description"

#: How a legacy wrapper spelled a boolean flag that is set.
CONF_TRUE_VALUES: frozenset[str] = frozenset({"true", "yes", "on", "1"})

#: Every legacy .conf key spelling the conversion reads, from either map above plus the
#: flags read on their own. Anything else in a .conf file lands nowhere, which
#: `report_unsupported_keys` reports.
CONF_KEYS_READ: frozenset[str] = frozenset(
    (
        RENDER_DESCRIPTION_KEY,
        *(key for keys in (*CONF_FIELD_KEYS.values(), *CONF_DEFAULT_KEYS.values()) for key in keys),
    )
)


def prompt_field_names() -> set[str]:
    """Return the server URL, ``auth_type`` and every field whose ``depends_on`` names it.

    Which of the dependent fields are actually asked for is decided by the wizard at
    runtime from the chosen ``auth_type``, so this only has to bound the prompts to the
    connection and authentication part of the model — SSL and timeout settings stay out.

    ``server_url`` belongs here even though the legacy .conf supplies it: the wizard
    validates its answers against the whole ``JiraRequirementReaderConfig``, in which it
    is the one required field. Leaving it out makes that validation fail with
    ``server_url: Field required`` and the wizard restart forever.
    """
    names = {SERVER_URL_FIELD, AUTH_TYPE_FIELD}
    for field_name, field_info in JiraRequirementReaderConfig.model_fields.items():
        dependency = get_field_extra(field_info).get(SCHEMA_KEYS["DEPENDS_ON"])
        if isinstance(dependency, dict) and AUTH_TYPE_FIELD in dependency:
            names.add(field_name)
    return names


def prompt_service_credentials() -> tuple[str, str] | None:
    """Ask for the service login and derive a fresh password hash and salt from it.

    The legacy wrappers know nothing about these credentials - they protect the requirement
    service's own HTTP API, not the requirement source behind it - so there is nothing to carry
    over from the file being converted. Asking here is what makes the generated config
    usable as written: the hash and salt are renewed from the password entered now.

    Returns:
        The ``(password_hash, salt)`` pair to write, or ``None`` when the user aborts.
    """
    click.echo("\n🔐 Service Credentials\n")
    click.echo("These log in to the requirement service itself, not to the requirement source.\n")

    username, password = setup_authentication()
    if username is None or password is None:
        return None

    return create_credentials(username, password)


def fields_from_conf(
    conf_data: dict[str, Any], key_map: dict[str, tuple[str, ...]]
) -> dict[str, Any]:
    """Collect the legacy entries named by *key_map*, keyed by model field name.

    The first key present for a field wins, and absent or empty entries are skipped so
    the model's own default applies instead of an empty string.
    """
    fields: dict[str, Any] = {}
    for field_name, conf_keys in key_map.items():
        for conf_key in conf_keys:
            value = conf_data.get(conf_key)
            if value not in (None, ""):
                fields[field_name] = value
                break
    return fields


def conf_defaults(conf_data: dict[str, Any]) -> dict[str, Any]:
    """Translate legacy .conf entries into prompt defaults keyed by model field name."""
    return fields_from_conf(conf_data, CONF_DEFAULT_KEYS)


def is_conf_flag_set(value: Any) -> bool:
    """Whether a legacy .conf entry spells a boolean flag that is set."""
    return str(value).strip().lower() in CONF_TRUE_VALUES


def rendered_fields_from_conf(conf_data: dict[str, Any]) -> dict[str, Any]:
    """Turn the legacy ``render_description`` switch into a ``rendered_fields`` entry.

    The old wrapper had one flag for one field: with it set, the Jira description was handed
    to TestBench as rendered HTML instead of as its raw markup. The reader generalized that
    into a list of fields to render, so the flag becomes the description field's entry in it.
    An unset flag - and any value that is not one of `CONF_TRUE_VALUES` - contributes nothing,
    leaving the model's empty default in place.
    """
    if not is_conf_flag_set(conf_data.get(RENDER_DESCRIPTION_KEY)):
        return {}
    return {RENDERED_FIELDS_FIELD: [DESCRIPTION_FIELD]}


def prompt_jira_auth_config(conf_data: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Ask how to authenticate against Jira and collect the credentials that implies.

    Delegates the prompting to the config wizard's ``prompt_model_fields`` restricted
    to the authentication fields of ``JiraRequirementReaderConfig``, so the auth types
    offered, the dependent credentials, masked input, environment-variable handling
    and validation all behave exactly as in ``testbench-requirement-service configure``.
    The Jira server URL is part of the prompts because the credentials are validated
    against it; it is pre-filled from the legacy .conf.

    Args:
        conf_data (dict | None): Parsed legacy .conf data used for prompt defaults.

    Returns:
        The collected connection and auth fields, or ``None`` when the user aborts or
        the jira extra is not installed.
    """
    conf_data = conf_data or {}

    try:
        check_reader_dependencies("jira", raise_on_missing=True)
    except ImportError as e:
        click.echo(f"\n{e}\n")
        return None

    auth_config = prompt_model_fields(
        JiraRequirementReaderConfig,
        existing_config=conf_defaults(conf_data),
        section_label="Jira Authentication",
        allowed_fields=prompt_field_names(),
    )
    if auth_config is None:
        return None

    finalize_jira_oauth2(auth_config)
    return auth_config


def finalize_jira_oauth2(auth_config: dict[str, Any]) -> None:
    """Apply the config wizard's post-prompt OAuth2 handling to *auth_config*.

    For the 3LO flow the refresh token is seeded into the token cache (obtaining one
    through the OAuth wizard when neither the prompt nor the cache provided it), and
    every Jira credential is moved into ``.env`` instead of the generated TOML.
    Mutates *auth_config* in place.
    """
    if str(auth_config.get(AUTH_TYPE_FIELD) or "").startswith(AUTH_OAUTH2_3LO):
        # The model declares oauth2_refresh_token as exclude=True: it belongs in the
        # token cache, not in a config file.
        refresh_token = auth_config.pop("oauth2_refresh_token", None)
        if not (isinstance(refresh_token, str) and refresh_token) and (
            not has_cached_refresh_token()
        ):
            refresh_token = run_jira_oauth_wizard(auth_config)
        if isinstance(refresh_token, str) and refresh_token:
            seed_oauth2_refresh_token(refresh_token)

    store_credentials_in_env(auth_config, JiraRequirementReaderConfig)


class _LegacyLineFormat(NamedTuple):
    """How one legacy wrapper format writes a flat `key<separator>value` line."""

    separator: str
    #: How an entry is spelled in this format, quoted back at the user in a parse error.
    line_example: str
    comment_prefixes: tuple[str, ...]
    strip_quotes: bool
    #: The separator, name and `--type` of the *other* format, so a file migrated as the
    #: wrong one can be told apart from a genuinely broken line.
    other_separator: str
    other_description: str
    other_source_type: str


_CONF_LINE_FORMAT = _LegacyLineFormat(
    separator=":",
    line_example="key: value",
    comment_prefixes=("#",),
    strip_quotes=True,
    other_separator="=",
    other_description="an Excel .properties file",
    other_source_type="excel",
)

_PROPERTIES_LINE_FORMAT = _LegacyLineFormat(
    separator="=",
    line_example="key=value",
    comment_prefixes=("#", "!"),
    strip_quotes=False,
    other_separator=":",
    other_description="a Jira .conf file",
    other_source_type="jira",
)


def _wrong_format_hint(line: str, line_format: _LegacyLineFormat) -> str:
    """Suggest the other `--type` when *line* is separated the other format's way.

    A wrapper file migrated as the wrong format fails on its very first entry, and the
    fix is a different `--type` rather than an edit to the file.
    """
    if line_format.other_separator not in line:
        return ""
    return (
        f" This line uses '{line_format.other_separator}' - is this "
        f"{line_format.other_description}? Migrate it with "
        f"--type {line_format.other_source_type}."
    )


def _parse_legacy_file(file_path: Path, line_format: _LegacyLineFormat) -> dict[str, Any]:
    """Read a flat legacy configuration file into a dictionary of raw string values.

    Every rejection names the file and the line number, because a legacy file is edited by
    hand and the user has to be able to find the entry being complained about.

    Raises:
        ConfConversionError: When the file is missing or unreadable, when a line carries no
            separator, or when a key is set twice to different values.
    """
    if not file_path.exists():
        raise ConfConversionError(f"Configuration file not found: {file_path}")

    try:
        # Not splitlines(): it also breaks at 0x85, which is an ellipsis in Windows-1252.
        lines = re.split(r"\r\n|\r|\n", read_legacy_text(file_path))
    except OSError as e:
        raise ConfConversionError(f"Failed to read {file_path.name}: {e}") from e

    config: dict[str, Any] = {}
    for number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith(line_format.comment_prefixes):
            continue

        if line_format.separator not in line:
            raise ConfConversionError(
                f"{file_path.name} line {number}: expected "
                f"'{line_format.line_example}', got '{line}'."
                f"{_wrong_format_hint(line, line_format)}"
            )

        raw_key, raw_value = line.split(line_format.separator, 1)
        key = raw_key.strip()
        value = raw_value.strip()
        if line_format.strip_quotes:
            value = value.removeprefix('"').removesuffix('"')

        previous = config.get(key)
        if previous is not None and previous != value:
            raise ConfConversionError(
                f"{file_path.name} line {number}: '{key}' is set twice, to '{previous}' and "
                f"'{value}'. Remove one of them before migrating."
            )
        config[key] = value

    return config


def parse_conf_file(file_path: Path) -> dict[str, Any]:
    """
    Parses a legacy Jira `.conf` file and returns its contents as a dictionary.

    Args:
        file_path (Path): The path to the configuration file.
    """
    return _parse_legacy_file(file_path, _CONF_LINE_FORMAT)


def _describe_validation_errors(error: ValidationError) -> str:
    """Render a ValidationError as a single ``field: message`` line per problem."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or '<config>'}: {item['msg']}"
        for item in error.errors()
    )


def recognized_legacy_keys(config_class: type[BaseModel]) -> set[str]:
    """Return every key spelling *config_class* reads: field names and validation aliases.

    The legacy key names live on the model itself, as the alias of each field, so asking
    the model is what keeps this from becoming a second list to maintain.
    """
    names: set[str] = set()
    for field_name, field_info in config_class.model_fields.items():
        names.add(field_name)
        alias = field_info.validation_alias
        if isinstance(alias, AliasChoices):
            names.update(str(choice) for choice in alias.choices)
        elif isinstance(alias, str):
            names.add(alias)
        if field_info.alias:
            names.add(field_info.alias)
    return names


def report_unsupported_keys(
    legacy_config: dict[str, Any],
    keys_read: set[str] | frozenset[str],
    composite_patterns: tuple[re.Pattern[str], ...] = (),
) -> list[str]:
    """Echo the legacy entries that nothing in the conversion reads, and return their keys.

    The reader models ignore what they do not know, so a legacy setting with no equivalent
    here is dropped without a word and the migration still reports success. Naming the keys
    is what lets the user tell a complete migration from a partial one - and the file being
    converted stays on disk, so a setting that mattered can be applied by hand.

    Which spellings count as read differs per format, so the caller says: a `.properties`
    file is handed to the model whole, and `recognized_legacy_keys` describes it, while a
    `.conf` file is read by this module's own key maps and the model never sees its keys -
    passing the model's fields for a `.conf` would silently accept a legacy `password`
    entry that nothing carries over.

    Args:
        legacy_config (dict): The legacy entries, in their own key spelling.
        keys_read (set): Every key spelling the conversion reads for this format.
        composite_patterns (tuple): Patterns for keys a `mode="before"` validator folds
            into a nested model, which no alias mentions.
    """
    recognized = set(keys_read)
    unsupported = sorted(
        key
        for key in legacy_config
        if key not in recognized
        and not any(pattern.fullmatch(key) for pattern in composite_patterns)
    )

    if unsupported:
        _echo_unsupported_report(unsupported)

    return unsupported


def _echo_unsupported_report(unsupported: list[str]) -> None:
    """Print *unsupported* as a framed block, one key per line.

    The migration ends in a wall of prompts and a success message, so a warning that is
    only two lines long is read as part of the noise. This is the one thing on screen the
    user has to act on, so it is framed like the wizard's own section headings, coloured,
    and listed one key per line - a comma-separated run of a dozen keys is skipped, not
    read.
    """
    rule = "\u2550" * 60
    click.echo(f"\n{rule}")
    click.secho(
        f"\u26a0\ufe0f  {len(unsupported)} legacy setting(s) were NOT carried over",
        fg="yellow",
        bold=True,
    )
    click.echo(rule)
    for key in unsupported:
        click.secho(f"  \u2022 {key}", fg="yellow")
    click.echo("\nNothing in the new configuration reads them. The legacy file is unchanged,")
    click.echo("so anything that still matters can be applied to the new file by hand.")
    click.echo(f"{rule}\n")


def build_reader_config(
    config_class: type[BaseModel], legacy_config: dict[str, Any], source: str
) -> dict[str, Any]:
    """Validate *legacy_config* against *config_class* and return it as a TOML-ready dict.

    The reader config models read the legacy key names themselves - through the
    ``AliasChoices`` on each field and, for Excel, the ``mode="before"`` normalization that
    reassembles control fields, transitions and UDFs. Validating here is therefore the whole
    conversion: values arrive typed instead of as property strings, unset options fall back to
    the model's documented defaults via ``merge_with_defaults`` rather than to a second set of
    defaults kept in this module, and anything the reader would reject at startup is reported
    now, while the .conf file being converted is still on screen.
    """
    try:
        return merge_with_defaults(legacy_config, config_class)
    except ValidationError as e:
        raise ConfConversionError(
            f"Cannot convert {source}: {_describe_validation_errors(e)}"
        ) from e


def build_service_toml(
    reader_class: str, reader_config: dict[str, Any], credentials: tuple[str, str]
) -> str:
    """Wrap a validated reader config in a ``RequirementServiceConfig`` and dump it as TOML.

    Host, port, logging and server settings come from the service model's defaults, so the
    generated file matches what ``testbench-requirement-service configure`` would write. The
    service credentials are asked for unless a ``(password_hash, salt)`` pair is supplied.

    Raises:
        ConfConversionError: When the interactive credentials setup is cancelled.
    """

    password_hash, salt = credentials
    service_config = RequirementServiceConfig(
        reader_class=reader_class,
        reader_config=reader_config,
        password_hash=password_hash,
        salt=salt,
    )
    return tomli_w.dumps({CONFIG_PREFIX: service_config.model_dump(mode="json", exclude_none=True)})


def parse_properties_file(file_path: Path) -> dict[str, Any]:
    """
    Parses a legacy `.properties` file and returns its contents as a dictionary.

    A `\\t` in a separator setting becomes a real tab, as Java reads it. Other values are
    left alone, so a Windows path such as `C:\\temp` is not mangled.

    Args:
        file_path (Path): The path to the .properties configuration file.
    """
    properties = _parse_legacy_file(file_path, _PROPERTIES_LINE_FORMAT)
    for key in PROPERTIES_SEPARATOR_KEYS:
        if key in properties:
            properties[key] = properties[key].replace("\\t", "\t")
    return properties


def generate_jira_base_toml(
    conf_data: dict[str, Any],
    auth_config: dict[str, Any] | None = None,
    credentials: tuple[str, str] | None = None,
) -> str:
    """
    Generates a TOML string for the Jira base configuration.

    Args:
        conf_data (dict): The configuration data.
        auth_config (dict | None): Authentication fields to write; a ``server_url``
            in it takes precedence over the one from the .conf. When omitted, the
            authentication type and the credentials it needs are asked for interactively.
        credentials (tuple | None): The service ``(password_hash, salt)`` to write. When
            omitted, the service login is asked for and the pair is generated from it.

    Raises:
        ConfConversionError: When the interactive authentication or credentials setup is
            cancelled, or when the result is not a valid ``JiraRequirementReaderConfig``.
    """
    if credentials is None:
        credentials = prompt_service_credentials()
        if credentials is None:
            raise ConfConversionError("Service credentials setup was cancelled")

    if auth_config is None:
        auth_config = prompt_jira_auth_config(conf_data)
        if auth_config is None:
            raise ConfConversionError("Jira authentication setup was cancelled")

    reader_config = build_reader_config(
        JiraRequirementReaderConfig,
        {
            **fields_from_conf(conf_data, CONF_FIELD_KEYS),
            **rendered_fields_from_conf(conf_data),
            **auth_config,
        },
        "the Jira .conf file",
    )
    report_unsupported_keys(conf_data, CONF_KEYS_READ)
    return build_service_toml(JIRA_READER_CLASS, reader_config, credentials)


def _absolute(path: str) -> str:
    """Return *path* as an absolute path, resolved against the current directory.

    A legacy wrapper may name its data directory relative to wherever it was started from.
    Carried over verbatim, that relative path would later be resolved against the service's
    working directory instead - a different directory whenever the service runs as a Windows
    service. Resolving it here pins it to the directory ``migrate`` was run in, which is the
    one the path was written for.
    """
    return str(Path(path).resolve())


def generate_excel_base_toml(
    properties: dict[str, Any], credentials: tuple[str, str] | None = None
) -> str:
    """
    Generates a TOML string for the Excel base configuration.

    Args:
        properties (dict): The parsed legacy `.properties` data, in its own key spelling.
        credentials (tuple | None): The service ``(password_hash, salt)`` to write. When
            omitted, the service login is asked for and the pair is generated from it.

    Raises:
        ConfConversionError: When the interactive credentials setup is cancelled, or when the
            result is not a valid ``ExcelRequirementReaderConfig``.
    """
    if credentials is None:
        credentials = prompt_service_credentials()
        if credentials is None:
            raise ConfConversionError("Service credentials setup was cancelled")

    reader_config = build_reader_config(
        ExcelRequirementReaderConfig, properties, "the Excel .properties file"
    )
    reader_config["requirementsDataPath"] = _absolute(reader_config["requirementsDataPath"])
    report_unsupported_keys(
        properties,
        recognized_legacy_keys(ExcelRequirementReaderConfig),
        LEGACY_COMPOSITE_KEY_PATTERNS,
    )
    return build_service_toml(EXCEL_READER_CLASS, reader_config, credentials)


def detect_source_type(legacy_path: Path) -> str | None:
    """Return the legacy wrapper format implied by *legacy_path*'s extension, if any."""
    return LEGACY_SOURCE_TYPES.get(legacy_path.suffix.lower())


def convert_legacy_config(legacy_path: Path, source_type: str | None = None) -> str:
    """Convert a legacy wrapper configuration file into a service TOML document.

    Pairs each legacy format with the parser that reads its key spelling and the generator
    that validates it against the matching reader model, so callers only supply the file.

    Args:
        legacy_path (Path): The legacy ``.conf`` or ``.properties`` file to convert.
        source_type (str | None): ``"jira"`` or ``"excel"``. Detected from the file
            extension when omitted.

    Raises:
        ConfConversionError: When the format cannot be detected, when the file cannot be
            parsed, when an interactive setup step is cancelled, or when the result is not
            a valid reader configuration.
    """
    source_type = source_type or detect_source_type(legacy_path)

    if source_type == "jira":
        return generate_jira_base_toml(parse_conf_file(legacy_path))
    if source_type == "excel":
        return generate_excel_base_toml(parse_properties_file(legacy_path))

    known = ", ".join(sorted(set(LEGACY_SOURCE_TYPES.values())))
    raise ConfConversionError(
        f"Cannot tell the legacy format of '{legacy_path.name}' from its extension. "
        f"Name the source type explicitly ({known})."
    )
