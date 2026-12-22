# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.3.4] - 2026-12-22

### Fixed
- `migrate` no longer aborts with a `UnicodeDecodeError` on legacy `.conf` / `.properties`
  files saved as Latin-1 (for example with an umlaut in a UDF name). UTF-8 files with a
  byte order mark are read correctly as well.
- `migrate` converts `\t` in the Excel `columnSeparator` and `arrayValueSeparator` settings
  to a real tab. It was carried over as a backslash and a `t`, which split quoted values
  containing a tab into the wrong columns.
- Excel reader: cell text such as `N/A`, `None`, `NA`, `null` or `NaN` is read as text, as the
  legacy Excel wrapper read it. pandas treated it as a missing value, so a requirement named
  `N/A` failed the import with `'requirement.name': empty at rows ...`.
- Excel reader: sorting by `requirement.hierarchyID` no longer fails with
  `TypeError: '<' not supported between instances of 'str' and 'int'` when numeric and
  non-numeric segments meet at one level, e.g. DOORS object numbers such as
  `1.00002.00000-00008` next to `1.00002.00001`.

## [1.3.3] - 2026-12-10

### Added
- Jira credentials can be stored encrypted on Windows: every credential environment
  variable accepts a `<VARIABLE>_DPAPI` variant holding the value encrypted with the
  Windows Data Protection API (DPAPI). On Windows the configuration wizard and `migrate`
  ask whether to store credentials encrypted for the current user, encrypted for the
  machine, or as plain text.
- `set-reader-credential` CLI command to set or replace a reader credential in `.env`
  (plain text or DPAPI-encrypted), e.g. to rotate the Jira password.

### Changed
- The service refuses to start when a `_DPAPI` value cannot be decrypted, or when more
  than one of `<VARIABLE>`, `<VARIABLE>_FILE` and `<VARIABLE>_DPAPI` is set. The message
  names the variable, never the value.
- `python-dateutil` 3.x and 4.x are now accepted (`>=2.9.0,<5.0.0`).

## [1.3.2] - 2026-11-26

### Added
- Jira credentials can be read from secret files: every credential environment variable
  (`JIRA_PASSWORD`, `JIRA_BEARER_TOKEN`, `JIRA_OAUTH2_CLIENT_SECRET`,
  `JIRA_OAUTH1_ACCESS_TOKEN`, `JIRA_OAUTH1_ACCESS_TOKEN_SECRET`, `JIRA_OAUTH1_KEY_CERT`)
  accepts a `<VARIABLE>_FILE` variant naming a file that holds the value.
- Support for Python 3.14 and 3.15. `pip install` succeeds on Windows without the
  Microsoft C++ Build Tools, including all extras.

### Changed
- Python 3.10 is no longer supported; the `excel` extra now requires pandas 3.
- The service serves `/docs`, `/docs/openapi.json` and `/docs/swagger-config` itself and
  no longer depends on `sanic-ext`, which pulled in PyYAML. PyYAML has no Python 3.15
  wheels and its source build fails without a C compiler.
- The `dev` extra installs `pre-commit` only on Python < 3.15 for the same reason;
  on 3.15 install it separately (for example with `pipx install pre-commit`).
- Updated dependency minimums: `python-dotenv` 1.2.4, the `sql` extra now requires
  SQLAlchemy 2.1.9 and PyMySQL 1.2.4; the build backend requires `flit_core` 4.2.
- `.env` is now looked up from the working directory first (then the installation
  directory as before).
- The configuration wizard and `migrate` store every Jira credential in `.env` instead of
  `config.toml`, and move credentials found in an existing `config.toml` into `.env`.
- A credential set in the environment or a `_FILE` now overrides the value in
  `config.toml`; a credential found in `config.toml` logs a warning at start.
- The service refuses to start when a `_FILE` cannot be read or is empty, or when both
  `<VARIABLE>` and `<VARIABLE>_FILE` are set. The message names the variable (and the
  file path), never the value.
- The wizard no longer pre-fills an existing credential into the masked prompt: press
  Enter to keep it, or type a new value to replace it.
- Re-running the wizard with a credential supplied through `<VARIABLE>_FILE` keeps the
  other existing settings as prompt defaults.

### Security
- `.env` and the OAuth2 token cache (`tmp/oauth2_tokens.toml`) are created readable and
  writable by the owner only on Linux and macOS.

## [1.3.1] - 2026-10-27

### Added
- At start the service logs a short summary of the configured reader (reader type and
  its source: JSONL path, Excel file and worksheet, or Jira server URL and
  authentication type) together with runtime information.

### Changed
- Sanic's startup banner (MOTD) and deprecation warnings are no longer printed, keeping
  the console output short.
- `requests` is now a declared runtime dependency.

## [1.3.0] - 2026-08-21

### Added
- `migrate` command to convert a legacy `.conf` (Jira) or `.properties` (Excel)
  wrapper configuration into a TOML configuration file. The converted values are
  validated against the reader models, the authentication settings and service
  credentials the legacy formats never carried are asked for interactively, and an
  existing configuration file is backed up before being replaced.
- Migration guide in `docs/migration.md` covering both legacy formats: which keys are
  carried over, what is asked for interactively, and how to reconnect the RMProxy.
- `migrate`: parse errors now name the file and the line number of the offending
  entry instead of failing with a generic message, and a file migrated as the wrong
  format is recognised — a line using the other format's separator suggests the
  matching `--type` rather than reporting a broken line.
- `migrate`: legacy entries that could not be carried over are listed after the
  conversion, including the composite Excel keys (`requirement.description.<n>`,
  `udf.attr<n>.*`) that no single reader field corresponds to.
- `migrate`: the legacy Jira `render_description` switch is converted into
  `rendered_fields = ["description"]`.
- Example configuration for the SQL reader in `examples/sql_config.toml`, documenting
  `database_url`, the connection-pool settings, user-defined attributes and the
  database schema the reader expects.

### Changed
- The standalone binary now bundles the SQL reader — `sqlalchemy` and `pymysql` are
  no longer excluded from the PyInstaller build, so `SqlRequirementReader` works in
  the packaged executable and not just in a pip install with the `[sql]` extra.
- `migrate`: the Excel `requirementsDataPath` is written as an absolute path resolved
  against the directory `migrate` was run in. A relative path carried over verbatim
  would otherwise be resolved against the service's working directory, which differs
  when the service runs as a Windows service.

### Fixed
- `migrate`: the legacy Jira `baseline` and `owner` keys were written under those
  names instead of the reader's `baseline_field` / `owner_field`, so both values were
  dropped during validation.

## [1.2.0] - 2026-07-30

### Added
- Jira reader: OAuth 2.0 2LO (service account) authentication via `auth_type = "oauth2 2LO (service account)"`, using the `client_credentials` grant. Access tokens are minted from `oauth2_client_id`/`oauth2_client_secret` alone and re-minted automatically — no user consent, no refresh token and no token cache on disk.
- Jira reader: `proxy_url` setting to route all Jira API requests through a forward proxy (e.g. `http://proxy.example.com:8080`). The OAuth 2.0 token endpoint is not covered by it and honors the `HTTPS_PROXY` environment variable instead.
- Documentation for the 2LO flow, the complete set of OAuth 2.0 settings, and the proxy setting in `docs/readers/jira.md` and `examples/jira_config.toml`.
- Jira: OAuth 2.0 3LO support for Jira Data Center — automatic Data Center
  detection, token requests against `{server_url}/rest/oauth2/1.0/token`
  (form-encoded, PKCE authorization-code exchange in the setup wizard), and
  API requests sent directly to the configured server URL instead of the
  Atlassian gateway.
- Jira: the short `auth_type` values `"oauth2 2LO"` and `"oauth2 3LO"` are
  accepted as aliases for the descriptive long forms.
- Documentation for OAuth 2.0 on Jira Data Center (automatic detection, the
  wizard's authorization-code exchange, troubleshooting) and the short
  `auth_type` aliases in `docs/readers/jira.md` and `examples/jira_config.toml`.

### Changed
- Jira reader: the OAuth 2.0 `auth_type` value was split into `oauth2 2LO (service account)` and `oauth2 3LO (user account)`. The previous value `oauth2` is no longer accepted — existing configurations using it must be updated to `oauth2 3LO (user account)`.

### Fixed
- Jira reader: `proxy_url` was passed to the `jira` package as an `options` entry, which that package ignores, so the proxy was not applied to any Jira REST request. It is now passed as the `proxies` constructor argument.
- Jira reader: removed a reference to a non-existent `oauth2_access_token` config field that could raise `AttributeError` when connecting with OAuth 2.0.
- Configuration wizard: `oauth2_client_secret` and other `*client_secret*` keys are now masked in the "view configuration" output instead of being printed in plain text.
- Jira reader: the startup prompt for a missing OAuth 2.0 refresh token now triggers for the 3LO auth type (it compared against the obsolete `"oauth2"` value and therefore never fired).
- Configuration wizard: the prompts for `oauth2_client_id`, `oauth2_client_secret` and `oauth2_refresh_token` were skipped when one of the descriptive auth-type labels (`oauth2 2LO (service account)` / `oauth2 3LO (user account)`) was selected, so the wizard finished with "Jira OAuth2 client credentials must be provided". The prompts now fire for both the short and the descriptive labels.
- Configuration wizard: the OAuth 2.0 refresh-token wizard is now given the collected reader configuration, so the Jira Data Center authorization-code exchange can use the just-entered `server_url` and client credentials instead of always reporting that they are missing.

## [1.1.0] - 2026-07-27

### Added
- Jira reader: OAuth 2.0 (3LO) authentication for Jira Cloud, using a refresh token to obtain and rotate short-lived access tokens at runtime.
  - New config fields: `oauth2_client_id`, `oauth2_client_secret`, `oauth2_refresh_token` and `oauth2_expires_at`, each also settable via `JIRA_OAUTH2_*` environment variables.
  - Setup wizard prompts for the OAuth2 refresh token and stores it in a runtime cache (`tmp/oauth2_tokens.toml`) rather than in `config.toml`; only the client ID/secret are persisted in configuration.
  - The service prompts for a missing refresh token on startup when OAuth2 is configured and no token is cached.
  - Automatic access-token refresh against `https://auth.atlassian.com/oauth/token`, with token cache persisted atomically to disk and a clear error prompting re-authorization when the refresh token is expired or revoked.
- Jira reader: support for Jira scoped API tokens via the Atlassian API gateway (`https://api.atlassian.com/ex/jira/{cloud_id}`), including automatic Cloud ID resolution.
- Jira reader: mutual TLS client-certificate support (`client_cert_path`, `client_key_path` / `JIRA_CLIENT_CERT_PATH`, `JIRA_CLIENT_KEY_PATH`) across all auth types.
- Documentation for OAuth 2.0 (3LO) setup, required scopes, and the client-certificate options in `docs/readers/jira.md`.
- Unit tests for the Jira OAuth2 token handling (`tests/unit/readers/jira/test_jira_oauth.py`).

### Changed
- Jira reader: requirement links now use the connected Jira site URL (`jira_client.site_url`) instead of the raw configured `server_url`, so links are correct when connecting through the gateway.
- Jira reader: added progress and diagnostic debug logging when processing user-defined attributes.

## [1.0.0] - 2026-04-20

### Added
- JSONL reader — serve requirements from `.jsonl` files (included in base install)
- Excel reader — supports `.xlsx`, `.xls`, `.csv`, `.tsv`, `.txt` (optional extra: `[excel]`)
- Jira reader — connects to Jira REST API (optional extra: `[jira]`)
- Unified REST API surface regardless of the underlying data source
- Interactive setup wizard (`testbench-requirement-service init`) for guided configuration generation
- `configure` CLI command to update an existing configuration interactively
- `set-credentials` CLI command to manage HTTP Basic Auth username and password
- CLI entry point `testbench-requirement-service start` with `--help` on all commands
- HTTP Basic Auth support
- HTTPS and mutual TLS (mTLS) support for production deployments
- Extensible reader interface — implement `RequirementReader` to connect any custom data source
- Built-in Swagger UI at `/docs` for interactive API exploration
- Windows service installation support
- Initial documentation under `docs/`

[Unreleased]: https://github.com/imbus/testbench-requirement-service/compare/v1.3.4...HEAD
[1.3.4]: https://github.com/imbus/testbench-requirement-service/compare/v1.3.3...v1.3.4
[1.3.3]: https://github.com/imbus/testbench-requirement-service/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/imbus/testbench-requirement-service/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/imbus/testbench-requirement-service/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/imbus/testbench-requirement-service/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/imbus/testbench-requirement-service/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/imbus/testbench-requirement-service/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/imbus/testbench-requirement-service/releases/tag/v1.0.0
