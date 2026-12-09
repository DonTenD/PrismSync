"""Command-line entry point for PrismSync.

``sync`` resolves a :class:`~prism_sync.models.VersionProfile`, queries the
remote resource version once, then runs the library's synchronization entry
point.  All terminal output funnels through :class:`Console` so the quiet,
verbose and non-interactive modes stay consistent.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ._console import (
    EXIT_INTERRUPTED,
    EXIT_NO_SELECTION,
    EXIT_PARTIAL,
    EXIT_PROFILE,
    EXIT_SYNC,
    EXIT_UPDATE_AVAILABLE,
    EXIT_USAGE,
    EXIT_VERSION,
    PROG,
    Console,
    _is_tty,
)

#: Re-exported so ``prism_sync.cli`` stays the single import point for
#: callers and tests that patch ``cli.EXIT_*`` or ``cli.Console``.
__all__ = [
    "EXIT_INTERRUPTED",
    "EXIT_NO_SELECTION",
    "EXIT_PARTIAL",
    "EXIT_PROFILE",
    "EXIT_SYNC",
    "EXIT_UPDATE_AVAILABLE",
    "EXIT_USAGE",
    "EXIT_VERSION",
    "PROG",
    "Console",
    "build_parser",
    "main",
    "run_check",
    "run_dry_run",
    "run_list_types",
    "run_menu",
    "run_profile_add",
    "run_profile_import",
    "run_sync",
    "select_profile",
]
from .catalog_client import discover_catalog_tree
from .catalog_stats import build_type_stats
from .downloader import AssetDownloader
from .errors import CatalogError
from .hosttools import (
    ExtractorInconclusive,
    ExtractorUnavailable,
    extract_android_version_hash,
)
from .http_client import HttpClient
from .manifest import decode_full_version
from .models import (
    MAX_JOBS,
    SyncOutcome,
    UnsupportedResourceType,
    VersionProfile,
)
from .plan import build_sync_plan
from .selection import Selection, parse_size, parse_types
from .state import SyncStateStore
from .sync import DEFAULT_STATE_FILE, sync_if_needed
from .version import (
    VersionError,
    check_version,
    load_profiles,
    project_root,
    resolve_profiles_path,
    resolve_remote_version,
    save_profiles,
)


class ProfileSelectionError(Exception):
    """A profile document could not be turned into a single profile."""


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the ``prism-sync`` command.

    Returns:
        The configured parser, with the ``sync`` subcommand attached.
    """
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Check, download and cache game resources.",
    )
    subcommands = parser.add_subparsers(dest="command", metavar="COMMAND")

    sync = subcommands.add_parser(
        "sync",
        help="synchronize resources into an output directory",
        description="Synchronize resources into an output directory.",
    )
    sync.add_argument(
        "--output",
        required=True,
        metavar="DIR",
        help="directory the resources are written to (required)",
    )
    sync.add_argument(
        "--profile",
        metavar="FILE",
        default=None,
        help=(
            "profile document to read; when omitted, the default lookup "
            "(./version_profiles.json, project root, user config) is used"
        ),
    )
    sync.add_argument(
        "--profile-name",
        metavar="NAME",
        default=None,
        help="profile to use when the document holds more than one",
    )
    sync.add_argument(
        "--types",
        metavar="LIST",
        default=None,
        help="comma separated resource types to keep, e.g. 'txt,png'",
    )
    sync.add_argument(
        "--max-size",
        metavar="SIZE",
        default=None,
        help="skip resources larger than this, e.g. '64KB' or '1.5MB'",
    )
    sync.add_argument(
        "--include",
        metavar="GLOB",
        action="append",
        default=[],
        help="keep only assets matching this pattern (repeatable)",
    )
    sync.add_argument(
        "--exclude",
        metavar="GLOB",
        action="append",
        default=[],
        help="drop assets matching this pattern (repeatable)",
    )
    sync.add_argument(
        "--all",
        action="store_true",
        help=(
            "synchronize every asset; required when no filter is given, "
            "since the full catalog is very large"
        ),
    )
    sync.add_argument(
        "--game-version",
        metavar="VERSION",
        default=None,
        help=(
            "game version used for the root catalog CRC; required with "
            "--resource-version when the profile would otherwise be skipped"
        ),
    )
    sync.add_argument(
        "--resource-version",
        metavar="VERSION",
        default=None,
        help=(
            "use this '<simple>@<base64>' resource version directly and skip "
            "the gRPC lookup"
        ),
    )
    sync.add_argument(
        "--check",
        action="store_true",
        help=(
            "compare the remote version with the local marker and exit; "
            "downloads nothing"
        ),
    )
    sync.add_argument(
        "--dry-run",
        action="store_true",
        help=("report what a sync would add, change or remove; writes nothing"),
    )
    sync.add_argument(
        "--list-types",
        action="store_true",
        help=("fetch the catalog and print per-type totals; downloads no assets"),
    )
    sync.add_argument(
        "--jobs",
        metavar="N",
        type=int,
        default=None,
        help="concurrent downloads (library default: 8)",
    )
    sync.add_argument(
        "--force",
        action="store_true",
        help="re-download even when the local file already looks valid",
    )
    sync.add_argument(
        "--verify",
        action="store_true",
        help="re-check assets whose transformed size cannot be derived",
    )
    sync.add_argument(
        "--deep",
        action="store_true",
        help=(
            "re-hash existing files with SHA-256 to detect corruption that "
            "keeps the file size unchanged; also forces a sync when the "
            "version already matches"
        ),
    )
    noise = sync.add_mutually_exclusive_group()
    noise.add_argument(
        "--quiet",
        action="store_true",
        help="suppress progress and routine output; errors are still shown",
    )
    noise.add_argument(
        "--verbose",
        action="store_true",
        help="print extra detail about each stage",
    )
    sync.add_argument(
        "--connect-timeout",
        metavar="SECONDS",
        type=float,
        default=None,
        help="HTTP connect timeout (library default: 10.0)",
    )
    sync.add_argument(
        "--read-timeout",
        metavar="SECONDS",
        type=float,
        default=None,
        help="HTTP read/write timeout (library default: 60.0)",
    )
    sync.add_argument(
        "--retries",
        metavar="N",
        type=int,
        default=None,
        help="HTTP retry attempts (library default: 3)",
    )
    sync.add_argument(
        "--base-url",
        metavar="URL",
        default=None,
        help="override the CDN base URL",
    )
    sync.add_argument(
        "--no-proxy",
        action="store_true",
        help="ignore proxy environment variables",
    )
    sync.add_argument(
        "--grpc-timeout",
        metavar="SECONDS",
        type=float,
        default=None,
        help="gRPC version query timeout (library default: 10.0)",
    )
    sync.add_argument(
        "--grpc-attempts",
        metavar="N",
        type=int,
        default=None,
        help="gRPC version query attempts (library default: 3)",
    )

    profile = subcommands.add_parser(
        "profile",
        help="manage the version profile document",
        description="Manage the version profile document.",
    )
    profile_commands = profile.add_subparsers(dest="profile_command", metavar="ACTION")

    import_device = profile_commands.add_parser(
        "import-device",
        help="read the version hash from a connected Android device",
        description=(
            "Extract the version hash from a running Android game and store it "
            "in the profile document. Requires a separate extractor tool, a "
            "rooted device and a running Frida server."
        ),
    )
    import_device.add_argument(
        "--profile",
        metavar="FILE",
        required=True,
        help="profile document to update (created when missing)",
    )
    import_device.add_argument(
        "--name",
        metavar="NAME",
        default=None,
        help="profile name to write (default: the game version)",
    )
    import_device.add_argument(
        "--extractor",
        metavar="CMD",
        action="append",
        default=None,
        help=(
            "extractor command; repeat for each argument, e.g. "
            "--extractor uv --extractor run --extractor prism-version-hash"
        ),
    )
    import_device.add_argument(
        "--extractor-project",
        metavar="DIR",
        default=None,
        help=(
            "PrismVersionHashExtractor project directory; implies "
            "'uv run --project DIR prism-version-hash'"
        ),
    )
    import_device.add_argument(
        "--timeout",
        metavar="SECONDS",
        type=float,
        default=300.0,
        help="extractor timeout (default: 300)",
    )
    import_device.add_argument(
        "--replace",
        action="store_true",
        help="overwrite an existing profile with the same name",
    )
    import_device.add_argument(
        "--yes",
        action="store_true",
        help="write without asking for confirmation",
    )
    import_device.add_argument(
        "--check-remote",
        action="store_true",
        help="also query gRPC with the imported hash and show the resource version",
    )

    add_profile = profile_commands.add_parser(
        "add",
        help="enter a game version and version hash interactively",
        description=(
            "Prompt for the game version and versionHash, then store them in "
            "the profile document. Values can also be passed as options, which "
            "skips the prompts."
        ),
    )
    add_profile.add_argument(
        "--profile",
        metavar="FILE",
        required=True,
        help="profile document to update (created when missing)",
    )
    add_profile.add_argument(
        "--name",
        metavar="NAME",
        default=None,
        help="profile name to write (default: the game version)",
    )
    add_profile.add_argument(
        "--game-version",
        metavar="VERSION",
        default=None,
        help="game version; prompts when omitted",
    )
    add_profile.add_argument(
        "--version-hash",
        metavar="HASH",
        default=None,
        help="40 character version hash; prompts when omitted",
    )
    add_profile.add_argument(
        "--replace",
        action="store_true",
        help="overwrite an existing profile with the same name",
    )
    add_profile.add_argument(
        "--yes",
        action="store_true",
        help="write without asking for confirmation",
    )
    return parser


# --------------------------------------------------------------------------
# Profile resolution
# --------------------------------------------------------------------------


def _has_explicit_default(document: object) -> bool:
    """Return whether ``document`` names a default profile explicitly."""
    if not isinstance(document, dict):
        return False
    return isinstance(document.get("default"), str)


def _announce_implicit_profile(console: Console, resolved: Path) -> None:
    """Say where an implicitly chosen profile document came from.

    ``resolve_profiles_path`` falls back past the current directory to the
    project root and then the user config directory.  When that happens the run
    is configured by a file the user never mentioned, which is exactly the kind
    of thing that turns into "why is it using that version hash?".

    The current directory is the obvious default, so it stays silent.

    Args:
        console: Sink for the notice.
        resolved: Path the lookup settled on.
    """
    try:
        is_local = resolved.parent.resolve() == Path.cwd().resolve()
    except OSError:  # pragma: no cover - both paths exist in practice
        is_local = False
    if is_local:
        return
    # ``notice`` rather than ``status``/``warning``: ``--quiet`` must not hide
    # the fact that the run is configured by a file the caller never named.
    console.notice(f"using profile from {resolved}")


def select_profile(
    path: str | Path | None,
    name: str | None,
    *,
    console: Console | None = None,
) -> VersionProfile:
    """Resolve the profile the caller asked for.

    The document is read once to decide whether a choice is needed, then
    handed to :func:`~prism_sync.version.load_profiles` for validation.

    Args:
        path: Profile document path, or ``None`` to use the default lookup.
        name: Explicit profile name, or ``None`` to fall back to the
            document's own default.
        console: When given, reports a profile that came from the fallback
            lookup rather than the current directory.  Implicit selection of a
            file the caller did not name is surprising enough to be worth one
            line of output.

    Returns:
        The selected profile.

    Raises:
        ProfileSelectionError: If the document is missing, malformed, holds
            several profiles without a default and no name was given, or the
            requested name does not exist.
    """
    resolved = resolve_profiles_path(path)
    if console is not None and path is None:
        _announce_implicit_profile(console, Path(resolved))

    try:
        raw = json.loads(Path(resolved).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProfileSelectionError(f"profile file not found: {resolved}") from exc
    except OSError as exc:
        raise ProfileSelectionError(
            f"cannot read profile file {resolved}: {exc}"
        ) from exc
    except Exception as exc:  # json.JSONDecodeError and unicode errors
        raise ProfileSelectionError(
            f"cannot parse profile file {resolved}: {exc}"
        ) from exc

    try:
        profiles, default_name = load_profiles(resolved)
    except VersionError as exc:
        raise ProfileSelectionError(str(exc)) from exc

    if name is not None:
        if name not in profiles:
            available = ", ".join(sorted(profiles))
            raise ProfileSelectionError(
                f"unknown profile {name!r} in {resolved}; available: {available}"
            )
        return profiles[name]

    if len(profiles) == 1:
        return next(iter(profiles.values()))

    if not _has_explicit_default(raw):
        available = ", ".join(sorted(profiles))
        raise ProfileSelectionError(
            f"{resolved} holds several profiles ({available}) and names no "
            "default; pass --profile-name"
        )

    return profiles[default_name]


# --------------------------------------------------------------------------
# Synchronization
# --------------------------------------------------------------------------


def _validate_jobs(jobs: int | None) -> str | None:
    """Return an error message when ``jobs`` is out of range, else ``None``."""
    if jobs is None:
        return None
    if not 1 <= jobs <= MAX_JOBS:
        return f"--jobs must be between 1 and {MAX_JOBS}, got {jobs}"
    return None


def build_selection(args: argparse.Namespace) -> Selection:
    """Turn the CLI filter flags into a :class:`~prism_sync.selection.Selection`.

    Args:
        args: Parsed ``sync`` arguments.

    Returns:
        The selection describing every filter the user supplied.

    Raises:
        ValueError: If ``--types`` or ``--max-size`` cannot be parsed.
    """
    types = parse_types(args.types) if args.types else None
    max_size = parse_size(args.max_size) if args.max_size else None
    return Selection(
        types=types,
        include=tuple(args.include),
        exclude=tuple(args.exclude),
        max_size=max_size,
    )


@dataclass(frozen=True, slots=True)
class ConnectionOptions:
    """Network settings gathered from the CLI flags.

    Every field is ``None`` (or ``False`` for ``no_proxy``) when the caller did
    not override it, so the library defaults still apply.
    """

    base_url: str | None = None
    connect_timeout: float | None = None
    read_timeout: float | None = None
    retries: int | None = None
    no_proxy: bool = False
    grpc_timeout: float | None = None
    grpc_attempts: int | None = None

    def client_kwargs(self) -> dict[str, object]:
        """Return the keyword arguments ``HttpClient`` should be built with."""
        kwargs: dict[str, object] = {}
        if self.base_url is not None:
            kwargs["base_url"] = self.base_url
        if self.connect_timeout is not None:
            kwargs["connect_timeout"] = self.connect_timeout
        if self.read_timeout is not None:
            kwargs["read_timeout"] = self.read_timeout
        if self.retries is not None:
            kwargs["retries"] = self.retries
        if self.no_proxy:
            kwargs["trust_env"] = False
        return kwargs

    def version_kwargs(self) -> dict[str, object]:
        """Return the keyword arguments ``resolve_remote_version`` accepts."""
        kwargs: dict[str, object] = {}
        if self.grpc_timeout is not None:
            kwargs["timeout"] = self.grpc_timeout
        if self.grpc_attempts is not None:
            kwargs["attempts"] = self.grpc_attempts
        return kwargs


def validate_connection(options: ConnectionOptions) -> str | None:
    """Return an error message for a bad connection option, else ``None``."""
    for name, value in (
        ("--connect-timeout", options.connect_timeout),
        ("--read-timeout", options.read_timeout),
        ("--grpc-timeout", options.grpc_timeout),
    ):
        if value is not None and value <= 0:
            return f"{name} must be positive, got {value}"
    if options.retries is not None and options.retries < 0:
        return f"--retries must be non-negative, got {options.retries}"
    if options.grpc_attempts is not None and options.grpc_attempts < 1:
        return f"--grpc-attempts must be at least 1, got {options.grpc_attempts}"
    if options.base_url is not None and not _is_valid_url(options.base_url):
        return f"--base-url is not a valid http(s) URL: {options.base_url!r}"
    return None


def _insecure_base_url_warning(options: ConnectionOptions) -> str | None:
    """Warn when ``--base-url`` would download over plain HTTP.

    The integrity of every object is still checked (stored size, ``x-goog-hash``
    MD5, SHA-256), so a plaintext mirror cannot corrupt a file unnoticed.  It
    can, however, observe traffic and fingerprint which resources are being
    fetched, which is why the downgrade is never silent.

    Args:
        options: Connection settings from the command line.

    Returns:
        The warning text, or ``None`` when the URL is https or unset.
    """
    if options.base_url is None:
        return None
    if not options.base_url.lower().startswith("http://"):
        return None
    return (
        f"--base-url {options.base_url!r} uses plain HTTP: transfers are not "
        "confidential; integrity is still verified, but use https outside a "
        "trusted local mirror"
    )


def _is_valid_url(value: str) -> bool:
    """Return whether ``value`` is an absolute http(s) URL with a host."""
    from urllib.parse import urlparse

    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _profile_for_explicit_version(
    args: argparse.Namespace,
    console: Console,
) -> VersionProfile | None:
    """Build the profile used together with ``--resource-version``.

    The resource version is supplied directly, so gRPC is skipped and the
    profile only supplies ``game_version`` for the root catalog CRC.  Explicit
    ``--profile`` / ``--profile-name`` are never silently ignored: they are
    still validated, and ``--game-version`` overrides the file's value.

    Args:
        args: Parsed ``sync`` arguments.
        console: Sink for warnings and errors.

    Returns:
        The profile to use, or ``None`` when the supplied profile is invalid.
    """
    explicit_profile = args.profile is not None or args.profile_name is not None
    file_game_version: str | None = None

    if explicit_profile:
        try:
            loaded = select_profile(args.profile, args.profile_name, console=console)
        except ProfileSelectionError as exc:
            console.error(str(exc))
            return None
        file_game_version = loaded.game_version
        console.debug("validated the supplied profile (--resource-version)")
    else:
        console.debug("skipping the profile lookup (--resource-version)")

    game_version = args.game_version or file_game_version or ""
    if not game_version:
        console.warning(
            "no --game-version given; the root catalog CRC will be derived "
            "from an empty game version, which usually fails. Pass "
            "--game-version or a profile with gameVersion."
        )
    return VersionProfile(game_version=game_version, version_hash="")


class _InvalidInput:
    """Sentinel returned by :func:`_resolve_remote` for a malformed version."""


_INVALID_INPUT = _InvalidInput()


def _resolve_remote(
    profile: VersionProfile,
    console: Console,
    *,
    resource_version: str | None,
    connection: ConnectionOptions,
) -> str | _InvalidInput | None:
    """Resolve the remote version, reporting CLI problems on ``console``.

    Returns:
        The resolved version, ``None`` when the remote lookup failed
        (:data:`EXIT_VERSION`) or :data:`_INVALID_INPUT` when the supplied
        resource version is malformed (:data:`EXIT_USAGE`).
    """
    if resource_version is not None:
        # Validate the user-supplied string up front instead of inferring the
        # source of a ValueError from the exception type alone.
        try:
            decode_full_version(resource_version)
        except ValueError as exc:
            console.error(f"invalid resource version: {exc}")
            return _INVALID_INPUT

    try:
        return resolve_remote_version(
            profile,
            resource_version=resource_version,
            **connection.version_kwargs(),  # type: ignore[arg-type]
        )
    except VersionError as exc:
        console.error(f"cannot resolve the remote version: {exc}")
        return None


def _remote_or_exit(
    profile: VersionProfile,
    console: Console,
    *,
    resource_version: str | None,
    connection: ConnectionOptions,
) -> tuple[str, None] | tuple[None, int]:
    """Resolve the remote version, or return the exit code that explains why not.

    The read-only commands all start with the same three steps: resolve the
    version, report the failure, and translate it into an exit code.  Sharing
    them keeps the exit-code mapping in one place.

    Args:
        profile: Version profile used for the gRPC call.
        console: Sink for the error message.
        resource_version: Explicit version supplied on the command line.
        connection: HTTP and gRPC overrides.

    Returns:
        ``(version, None)`` on success, ``(None, exit_code)`` on failure.
    """
    remote = _resolve_remote(
        profile,
        console,
        resource_version=resource_version,
        connection=connection,
    )
    if remote is None:
        return None, EXIT_VERSION
    if isinstance(remote, _InvalidInput):
        return None, EXIT_USAGE
    return remote, None


def _read_only_conflict(args: argparse.Namespace) -> str | None:
    """Return an error message for flags a read-only command cannot honour.

    ``--force`` and an explicit ``--jobs`` only make sense while downloading.
    ``--check`` additionally compares a global version, so resource filters
    would be silently ignored and are rejected instead.
    """
    if args.force:
        flag = "--check" if args.check else "--list-types"
        return f"{flag} downloads nothing; --force is not supported"
    if args.jobs is not None:
        flag = "--check" if args.check else "--list-types"
        return f"{flag} downloads nothing; --jobs is not supported"
    if args.check and _selection_requested(args):
        return (
            "--check is a global version check and does not support resource "
            "filters (--types, --include, --exclude, --max-size)"
        )
    return None


def _selection_requested(args: argparse.Namespace) -> bool:
    """Report whether any resource filter flag was given explicitly."""
    return bool(
        args.types is not None
        or args.max_size is not None
        or args.include
        or args.exclude
    )


def run_check(
    output: str,
    profile: VersionProfile,
    console: Console,
    *,
    selection: Selection | None = None,
    resource_version: str | None = None,
    connection: ConnectionOptions | None = None,
) -> int:
    """Compare the remote version with the local marker and stop.

    Nothing is downloaded and neither the version marker nor the state
    snapshot is written.

    Returns:
        ``0`` when up to date, ``1`` when an update is available, ``4`` when
        the remote version cannot be resolved or the version string is invalid.
    """
    conn = connection if connection is not None else ConnectionOptions()
    remote, failure = _remote_or_exit(
        profile,
        console,
        resource_version=resource_version,
        connection=conn,
    )
    if remote is None:
        return failure if failure is not None else EXIT_VERSION

    check = check_version(profile, output, remote, selection)
    local = check.local
    console.result(f"remote resource version: {check.remote_resource_version}")
    if local is None:
        console.result("local resource version: (none)")
        console.result("status: update-available (no local version marker)")
        return EXIT_UPDATE_AVAILABLE

    console.result(f"local resource version: {local.resource_version}")
    if check.up_to_date:
        console.result("status: up-to-date")
        return 0
    console.result(f"status: update-available ({check.reason})")
    return EXIT_UPDATE_AVAILABLE


def _catalog_error(console: Console, exc: Exception) -> int:
    """Report a catalog/planning failure and return the shared exit code."""
    console.error(f"cannot read the catalog: {exc}")
    return EXIT_SYNC


def run_list_types(
    output: str,
    profile: VersionProfile,
    console: Console,
    *,
    selection: Selection | None = None,
    resource_version: str | None = None,
    connection: ConnectionOptions | None = None,
) -> int:
    """Fetch the catalog and print per-type totals without downloading.

    Assets are never fetched.  The catalog is read from the cache when it is
    present; when it has to be downloaded the result is **not** written back,
    so this command cannot disturb an existing cache directory.

    Returns:
        ``0`` on success, ``4`` when the remote version cannot be resolved and
        ``5`` when the catalog cannot be fetched or parsed.
    """
    from pathlib import Path

    conn = connection if connection is not None else ConnectionOptions()
    remote, failure = _remote_or_exit(
        profile,
        console,
        resource_version=resource_version,
        connection=conn,
    )
    if remote is None:
        return failure if failure is not None else EXIT_VERSION

    try:
        with HttpClient(**conn.client_kwargs()) as client:  # type: ignore[arg-type]
            assets, _assetinfo = discover_catalog_tree(
                client,
                remote,
                game_version=profile.game_version,
                output=Path(output),
                writable=False,
            )
    except KeyboardInterrupt:
        console.error("interrupted")
        return EXIT_INTERRUPTED
    except Exception as exc:
        return _catalog_error(console, exc)

    active = selection if selection is not None else Selection()
    stats = build_type_stats(assets, active)

    console.result(f"remote resource version: {remote}")
    console.result(f"{'type':<24}{'count':>8}{'bytes':>16}{'selected':>10}")
    total_count = 0
    total_bytes = 0
    for stat in stats:
        total_count += stat.count
        total_bytes += stat.bytes
        console.result(
            f"{stat.type_name:<24}{stat.count:>8}{stat.bytes:>16}"
            f"{stat.selected_count:>10}"
        )
    console.result(f"{'total':<24}{total_count:>8}{total_bytes:>16}")
    return 0


def _load_previous_files(
    store: SyncStateStore,
    console: Console,
) -> dict[str, dict[str, object]]:
    """Read the prior per-file records, tolerating a missing snapshot.

    A dry run must not fail just because nothing has been synced yet, and a
    damaged snapshot is treated as empty just like the real sync does.

    Args:
        store: Snapshot location for the output directory.
        console: Sink for the diagnostics.

    Returns:
        Previous ``files`` records keyed by relative path; empty when absent.
    """
    if not store.path.exists():
        console.debug("no previous sync state; nothing can be classified as removed")
        return {}
    try:
        state = store.load()
    except (OSError, ValueError) as exc:
        console.warning(f"cannot read the previous sync state: {exc}")
        return {}
    files = state.get("files", {})
    if not isinstance(files, dict):
        console.warning("ignoring an invalid files field in the sync state")
        return {}
    return {str(path): info for path, info in files.items() if isinstance(info, dict)}


def _format_bytes(value: int) -> str:
    """Render a byte count with a binary unit suffix."""
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def run_dry_run(
    output: str,
    profile: VersionProfile,
    console: Console,
    *,
    selection: Selection | None = None,
    force: bool = False,
    verify: bool = False,
    deep: bool = False,
    resource_version: str | None = None,
    connection: ConnectionOptions | None = None,
) -> int:
    """Report what a sync would add, change or remove without touching disk.

    The catalog is read with ``writable=False`` (an existing cache is used and
    never rewritten) and every asset is classified through
    :meth:`~prism_sync.downloader.AssetDownloader.classify_existing`, which only
    reads.  No asset is downloaded, no state snapshot is written and the output
    directory is never created.

    Returns:
        ``0`` on success (regardless of what the plan contains), ``4`` when the
        remote version cannot be resolved, ``2`` for a malformed explicit
        version and ``5`` when the catalog cannot be read.
    """
    conn = connection if connection is not None else ConnectionOptions()
    remote, failure = _remote_or_exit(
        profile,
        console,
        resource_version=resource_version,
        connection=conn,
    )
    if remote is None:
        return failure if failure is not None else EXIT_VERSION

    target = Path(output)
    store = SyncStateStore(target / DEFAULT_STATE_FILE)
    previous = _load_previous_files(store, console)

    try:
        with HttpClient(**conn.client_kwargs()) as client:  # type: ignore[arg-type]
            assets, _assetinfo = discover_catalog_tree(
                client,
                remote,
                game_version=profile.game_version,
                output=target,
                writable=False,
            )
            downloader = AssetDownloader(
                client,
                force=force,
                verify=verify,
                deep=deep,
                previous_entries=previous,
            )
            plan = build_sync_plan(
                assets,
                output=target,
                selection=selection,
                previous_entries=previous,
                downloader=downloader,
            )
    except KeyboardInterrupt:
        console.error("interrupted")
        return EXIT_INTERRUPTED
    except Exception as exc:
        return _catalog_error(console, exc)

    console.result(f"remote resource version: {remote}")
    console.result(f"output: {target} (dry run, nothing is written)")
    console.result(f"catalog assets: {plan.total_count}")
    if plan.selection:
        console.result(f"selection: {plan.selection}")
    console.result(f"selected: {plan.selected_count}")
    console.result(f"added: {plan.added_count}")
    console.result(f"changed: {plan.changed_count}")
    console.result(f"unchanged: {plan.unchanged_count}")
    console.debug(
        "classification uses file size; --deep adds SHA-256, "
        "--verify re-downloads assets whose size cannot be derived"
    )
    console.result(
        f"removed: {plan.removed_count} "
        "(previously tracked in sync state, no longer in the catalog; "
        "nothing is deleted)"
    )
    console.result(f"downloads: {plan.added_count + plan.changed_count}")
    console.result(f"estimated download: {_format_bytes(plan.required_bytes)}")
    if plan.free_bytes is None:
        console.result("free space: unavailable")
        console.result("enough space: unknown")
    else:
        console.result(f"free space: {_format_bytes(plan.free_bytes)}")
        verdict = "yes" if plan.enough_space else "no"
        console.result(f"enough space: {verdict}")
    return 0


def _extractor_argv(args: argparse.Namespace) -> list[str] | None:
    """Return the extractor command line, or ``None`` when none was given.

    Args:
        args: Parsed ``profile import-device`` arguments.

    Returns:
        The argument vector, or ``None`` when the caller supplied neither
        ``--extractor`` nor ``--extractor-project``.
    """
    if args.extractor:
        return list(args.extractor)
    if args.extractor_project:
        return [
            "uv",
            "run",
            "--project",
            str(args.extractor_project),
            "prism-version-hash",
        ]
    return None


def _confirm(prompt: str) -> bool:
    """Ask the user a yes/no question on the terminal.

    Args:
        prompt: Question shown to the user.

    Returns:
        ``True`` when the answer starts with ``y`` (case-insensitive).
    """
    try:
        answer = input(f"{prompt} [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower().startswith("y")


_HASH_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def _prompt_line(prompt: str, default: str | None = None) -> str | None:
    """Read one line from the terminal.

    Args:
        prompt: Text shown before the cursor.
        default: Value returned when the user submits an empty line.

    Returns:
        The typed value, or ``None`` when input was cancelled.
    """
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    answer = answer.strip()
    if not answer:
        return default
    return answer


def _prompt_candidates(console: Console, known: list[str]) -> str | None:
    """Offer the known hashes so the user can pick one or type a new value.

    Returns:
        The chosen hash, or ``None`` when input was cancelled.
    """
    if not known:
        return _prompt_line("versionHash")

    console.status("known hashes:")
    for index, value in enumerate(known, 1):
        console.status(f"  {index}. {value}")
    console.status(f"  {len(known) + 1}. enter a new hash")

    while True:
        choice = _prompt_line(f"choose 1-{len(known) + 1}", default="1")
        if choice is None:
            return None
        if choice.isdigit():
            number = int(choice)
            if 1 <= number <= len(known):
                return known[number - 1]
            if number == len(known) + 1:
                return _prompt_line("versionHash")
        console.error(f"invalid choice: {choice!r}")


#: Menu entries shown when the CLI is started without arguments.
_MENU: tuple[tuple[str, str, str], ...] = (
    ("sync", "synchronize resources into an output directory", "sync"),
    ("check", "compare the remote version with the local marker (read-only)", "check"),
    ("dry-run", "show what a sync would add, change or remove (read-only)", "dry_run"),
    ("list-types", "print per-type catalog totals (read-only)", "list_types"),
    ("profile-add", "enter a gameVersion and versionHash", "profile_add"),
    (
        "profile-import",
        "read the versionHash from a connected Android device",
        "profile_import",
    ),
)


def _print_menu() -> None:
    """Show the interactive menu on standard output."""
    print("PrismSync - choose an action:", file=sys.stdout)
    print("", file=sys.stdout)
    for index, (label, description, _action) in enumerate(_MENU, 1):
        print(f"  {index}. {label:<15} {description}", file=sys.stdout)
    print("  q. quit", file=sys.stdout)
    print("", file=sys.stdout)


def _ask(prompt: str, *, default: str | None = None) -> str | None:
    """Read one answer, returning ``None`` when the user cancels.

    Args:
        prompt: Text shown to the user.
        default: Value used when the answer is empty.

    Returns:
        The trimmed answer, or ``None`` on EOF / Ctrl-C.
    """
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ")
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stdout)
        return None
    answer = answer.strip()
    return answer or default


def _menu_pick() -> str | None:
    """Prompt for a menu entry and return its action name."""
    while True:
        _print_menu()
        choice = _ask(f"select 1-{len(_MENU)}")
        if choice is None or choice.lower() in ("q", "quit", "exit"):
            return None
        if choice.isdigit():
            number = int(choice)
            if 1 <= number <= len(_MENU):
                return _MENU[number - 1][2]
        print(f"invalid choice: {choice!r}", file=sys.stdout)


def _project_dir() -> Path:
    """Return the project root used for menu defaults.

    ``project_root()`` resolves to the checkout that contains this package, so
    the default paths do not depend on the current working directory.
    """
    return project_root()


def _default_output_dir() -> str:
    """Return the default output directory as an absolute path."""
    return str(_project_dir() / "assets")


def _default_profile_path() -> str:
    """Return the default profile document as an absolute path."""
    return str(_project_dir() / "version_profiles.json")


def _describe_existing_output(path: Path) -> str | None:
    """Return a short note when ``path`` already holds a previous sync."""
    if not path.is_dir():
        return None
    state = path / DEFAULT_STATE_FILE
    if state.is_file():
        try:
            data = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return f"{path} already contains a sync state (unreadable)"
        files = data.get("files")
        count = len(files) if isinstance(files, dict) else 0
        version = data.get("resourceVersion")
        detail = f"{count} recorded files" if count else "no recorded files"
        if isinstance(version, str) and version:
            detail += f", resourceVersion {version}"
        return f"{path} already holds a sync ({detail})"
    if any(path.iterdir()):
        return f"{path} already exists and is not empty"
    return f"{path} already exists (empty)"


def _describe_existing_profile(path: Path, console: Console) -> str | None:
    """Return a short note when ``path`` already holds profiles."""
    if not path.is_file():
        return None
    known = _load_existing_profiles(str(path), console)
    if not known:
        return f"{path} already exists"
    names = ", ".join(sorted(known))
    return f"{path} already holds {len(known)} profile(s): {names}"


def _menu_ask_path(console: Console) -> str | None:
    """Ask for the output directory, defaulting to ``./assets``."""
    default = _default_output_dir()
    note = _describe_existing_output(Path(default))
    if note is not None:
        console.warning(note)
    answer = _ask("output directory", default=default)
    if answer is None or not answer.strip():
        console.warning("cancelled; nothing was changed")
        return None
    chosen = Path(answer.strip())
    if chosen != Path(default):
        other = _describe_existing_output(chosen)
        if other is not None:
            console.warning(other)
    return str(chosen)


def _offer_profile_save(
    console: Console,
    path: str,
    profile: VersionProfile,
) -> None:
    """Store the entered profile so the next action can reuse it.

    The read-only commands only need a profile in memory, so the value would
    otherwise be lost as soon as the action finishes.  Writing it keeps the
    document in sync with what the user typed.

    Args:
        console: Sink for prompts and diagnostics.
        path: Profile document to write.
        profile: The values just entered.
    """
    target = Path(path)
    loaded = _load_existing_profiles(path, console) if target.exists() else {}
    if loaded is None:
        return
    existing: dict[str, VersionProfile] = loaded
    if existing and profile.game_version in existing:
        if existing[profile.game_version].version_hash == profile.version_hash:
            return
        console.status(
            f"{target} already holds a different hash for "
            f"{profile.game_version!r}; it was left unchanged"
        )
        return

    if not _confirm(f"save this profile to {target}?"):
        return

    updated = dict(existing)
    updated[profile.game_version] = profile
    default_name = _default_of(path) if existing else profile.game_version
    try:
        save_profiles(path, updated, default_name)
    except (OSError, ValueError, VersionError) as exc:
        console.warning(f"cannot write {path}: {exc}")
        return
    console.result(f"wrote profile {profile.game_version!r} to {path}")


def _menu_ask_profile(
    console: Console,
    path: str,
    *,
    previous_version: str | None = None,
) -> VersionProfile | None:
    """Ask for a gameVersion and versionHash and return a profile.

    Existing profiles in ``path`` are offered as suggestions so a known value
    can be reused without typing it again.  ``previous_version`` is used when
    the document holds nothing usable, so pressing Enter always works.

    Args:
        console: Sink for prompts and diagnostics.
        path: Profile document used to look up existing values.
        previous_version: Game version entered earlier in this session.

    Returns:
        The profile, or ``None`` when the user cancels or the input is invalid.
    """
    known = _load_existing_profiles(path, console)
    if known is None:
        return None

    versions = sorted(known)
    suggested_version = versions[-1] if versions else previous_version
    if suggested_version:
        game_version = _ask("gameVersion", default=suggested_version)
        if game_version is None or not game_version.strip():
            console.warning("cancelled; back to the menu")
            return None
    else:
        # No stored version to fall back on, so Enter cannot choose one.
        # Say so instead of treating an empty line as a cancellation.
        console.status("no gameVersion is known yet, please type one")
        game_version = _ask("gameVersion")
        if game_version is None:
            console.warning("cancelled; back to the menu")
            return None
        if not game_version.strip():
            console.error(
                "gameVersion is required: it is part of the root catalog CRC. "
                "Nothing was changed."
            )
            return None
    game_version = game_version.strip()

    version_hash: str | None
    hashes: list[str] = []
    for profile in known.values():
        if profile.version_hash and profile.version_hash not in hashes:
            hashes.append(profile.version_hash)

    if hashes:
        console.status("known hashes:")
        for index, value in enumerate(hashes, 1):
            console.status(f"  {index}. {value}")
        console.status(f"  {len(hashes) + 1}. enter a new hash")
        choice = _ask(f"choose 1-{len(hashes) + 1}", default="1")
        if choice is None:
            console.warning("cancelled; nothing was changed")
            return None
        if not choice.isdigit() or not 1 <= int(choice) <= len(hashes) + 1:
            console.error(f"invalid choice: {choice!r}")
            return None
        if int(choice) <= len(hashes):
            version_hash = hashes[int(choice) - 1]
        else:
            version_hash = _ask("versionHash")
    else:
        version_hash = _ask("versionHash")

    if version_hash is None:
        console.warning("cancelled; nothing was changed")
        return None
    version_hash = version_hash.strip().lower()
    if not _HASH_RE.match(version_hash):
        console.error(
            f"versionHash must be 40 hexadecimal characters, got {version_hash!r}"
        )
        return None
    return VersionProfile(game_version=game_version, version_hash=version_hash)


def run_menu() -> int:
    """Run an interactive menu, used when the CLI gets no arguments.

    Cancelling an action returns to the menu instead of exiting, so a mistyped
    answer never loses the session.  Only ``q`` leaves.

    Returns:
        The exit status of the last action, or ``EXIT_USAGE`` when the user
        quits without running anything.
    """
    last_status = EXIT_USAGE
    previous_version: str | None = None

    while True:
        matched = _menu_dispatch(previous_version)
        if matched is None:
            print("nothing to do", file=sys.stdout)
            return last_status
        status, used_version = matched
        last_status = status
        if used_version:
            previous_version = used_version


def _menu_dispatch(
    previous_version: str | None,
) -> tuple[int, str | None] | None:
    """Run one menu action.

    Returns:
        ``(exit status, game version used)``, or ``None`` to leave the menu.
    """
    action = _menu_pick()
    if action is None:
        return None

    if action == "profile_add":
        console = Console(command="profile add")
        default = _default_profile_path()
        note = _describe_existing_profile(Path(default), console)
        if note is not None:
            console.status(note)
        path = _ask("profile document", default=default)
        if path is None:
            return EXIT_USAGE, None
        path = str(Path(path.strip()))
        profile = _menu_ask_profile(console, path, previous_version=previous_version)
        if profile is None:
            return EXIT_USAGE, None
        name = _ask("profile name", default=profile.game_version)
        if name is None:
            return EXIT_USAGE, None
        status = run_profile_add(
            console,
            profile_path=path,
            name=name,
            game_version=profile.game_version,
            version_hash=profile.version_hash,
            replace=False,
            assume_yes=False,
        )
        return status, profile.game_version

    console = Console(command="sync")

    if action == "profile_import":
        default = _default_profile_path()
        note = _describe_existing_profile(Path(default), console)
        if note is not None:
            console.status(note)
        path = _ask("profile document", default=default)
        if path is None:
            return EXIT_USAGE, None
        path = str(Path(path.strip()))
        project = _ask("PrismVersionHashExtractor directory")
        if project is None or not project.strip():
            console.error("an extractor directory is required")
            return EXIT_USAGE, None
        status = run_profile_import(
            console,
            profile_path=path,
            name=None,
            extractor=["uv", "run", "--project", project.strip(), "prism-version-hash"],
            timeout=300.0,
            replace=False,
            assume_yes=False,
            check_remote=False,
        )
        return status, None

    output = _menu_ask_path(console)
    if output is None:
        return EXIT_USAGE, None

    default_doc = _default_profile_path()
    note = _describe_existing_profile(Path(default_doc), console)
    if note is not None:
        console.status(note)
    doc = _ask("profile document", default=default_doc)
    if doc is None or not doc.strip():
        console.warning("cancelled; nothing was changed")
        return EXIT_USAGE, None

    profile = _menu_ask_profile(
        console, str(Path(doc.strip())), previous_version=previous_version
    )
    if profile is None:
        return EXIT_USAGE, None

    _offer_profile_save(console, str(Path(doc.strip())), profile)

    if action == "sync":
        status = run_sync(output, profile, console)
    elif action == "check":
        status = run_check(output, profile, console)
    elif action == "dry_run":
        status = run_dry_run(output, profile, console)
    else:
        status = run_list_types(output, profile, console)
    return status, profile.game_version


def run_profile_add(
    console: Console,
    *,
    profile_path: str,
    name: str | None,
    game_version: str | None,
    version_hash: str | None,
    replace: bool,
    assume_yes: bool,
) -> int:
    """Collect a game version and version hash from the terminal and store them.

    Missing values are prompted for, so the command works without any options
    beyond ``--profile``.  Existing profiles are shown so a known hash can be
    reused with a single keystroke.

    Returns:
        ``0`` on success, ``2`` for bad input, ``3`` for profile problems.
    """
    existing = _load_existing_profiles(profile_path, console)
    if existing is None:
        return EXIT_PROFILE

    known_hashes: list[str] = []
    for profile in existing.values():
        if profile.version_hash and profile.version_hash not in known_hashes:
            known_hashes.append(profile.version_hash)

    if game_version is None:
        defaults = sorted(existing)
        suggestion = defaults[-1] if defaults else None
        game_version = _prompt_line("gameVersion", default=suggestion)
        if game_version is None:
            console.warning("aborted; the profile document was not changed")
            return EXIT_USAGE
    game_version = game_version.strip()
    if not game_version:
        console.error("gameVersion must not be empty")
        return EXIT_USAGE

    if version_hash is None:
        version_hash = _prompt_candidates(console, known_hashes)
        if version_hash is None:
            console.warning("aborted; the profile document was not changed")
            return EXIT_USAGE
    version_hash = version_hash.strip()
    if not _HASH_RE.match(version_hash):
        console.error(
            f"versionHash must be 40 hexadecimal characters, got {version_hash!r}"
        )
        return EXIT_USAGE
    version_hash = version_hash.lower()

    profile_name = name or game_version
    profile = VersionProfile(game_version=game_version, version_hash=version_hash)

    console.result(f"game version: {game_version}")
    console.result(f"version hash: {version_hash}")
    console.result(f"profile name: {profile_name}")

    if profile_name in existing and not replace:
        console.error(
            f"profile {profile_name!r} already exists in {profile_path}; "
            "pass --replace to overwrite it"
        )
        return EXIT_PROFILE

    if not assume_yes:
        action = "overwrite" if profile_name in existing else "write"
        if not _confirm(f"{action} profile {profile_name!r} in {profile_path}?"):
            console.warning("aborted; the profile document was not changed")
            return EXIT_USAGE

    updated = dict(existing)
    updated[profile_name] = profile
    current_default = _default_of(profile_path) if existing else ""
    default_name = current_default or profile_name
    try:
        save_profiles(profile_path, updated, default_name)
    except (OSError, ValueError, VersionError) as exc:
        console.error(f"cannot write {profile_path}: {exc}")
        return EXIT_PROFILE
    console.result(f"wrote profile {profile_name!r} to {profile_path}")
    return 0


def run_profile_import(
    console: Console,
    *,
    profile_path: str,
    name: str | None,
    extractor: list[str] | None,
    timeout: float,
    replace: bool,
    assume_yes: bool,
    check_remote: bool,
) -> int:
    """Extract a version hash from a device and store it in the profile file.

    The hash comes from an external extractor; this function only validates
    what it receives.  Nothing is downloaded and no sync state is touched.

    Args:
        console: Sink for all user-facing output.
        profile_path: Profile document to create or update.
        name: Profile name to write; defaults to the game version.
        extractor: Extractor argument vector, excluding ``--json``.
        timeout: Seconds to wait for the extractor.
        replace: Overwrite an existing profile with the same name.
        assume_yes: Skip the confirmation prompt.
        check_remote: Also resolve the resource version over gRPC.

    Returns:
        ``0`` on success, ``2`` for bad input, ``3`` for profile problems and
        ``4`` when the extractor fails or the remote lookup is rejected.
    """
    if extractor is None:
        console.error(
            "no extractor given: pass --extractor-project DIR or "
            "--extractor CMD (repeat the flag once per argument)"
        )
        return EXIT_USAGE

    console.status(f"running the extractor {extractor[0]} ...")
    try:
        result = extract_android_version_hash(extractor, timeout=timeout)
    except ExtractorUnavailable as exc:
        console.error(f"extractor unavailable: {exc}")
        return EXIT_VERSION
    except ExtractorInconclusive as exc:
        console.error(f"extractor result rejected: {exc}")
        return EXIT_VERSION

    if not result.game_version:
        console.error(
            "the extractor did not report a game version, which is required "
            "to name and validate the profile; check that the device is "
            "reachable over adb"
        )
        return EXIT_VERSION

    game_version = result.game_version
    profile_name = name or game_version
    profile = VersionProfile(
        game_version=game_version,
        version_hash=result.version_hash,
    )

    console.result(f"device: {result.device or 'unknown'}")
    console.result(f"game version: {game_version}")
    console.result(f"version hash: {result.version_hash}")
    console.result(f"profile name: {profile_name}")

    existing = _load_existing_profiles(profile_path, console)
    if existing is None:
        return EXIT_PROFILE

    if profile_name in existing and not replace:
        console.error(
            f"profile {profile_name!r} already exists in {profile_path}; "
            "pass --replace to overwrite it"
        )
        return EXIT_PROFILE

    same_hash = [
        other
        for other, known in existing.items()
        if known.version_hash == result.version_hash and other != profile_name
    ]
    if same_hash:
        console.warning(
            f"the same hash is already stored as profile(s): "
            f"{', '.join(sorted(same_hash))}"
        )

    if not assume_yes:
        action = "overwrite" if profile_name in existing else "write"
        if not _confirm(f"{action} profile {profile_name!r} in {profile_path}?"):
            console.warning("aborted; the profile document was not changed")
            return EXIT_USAGE

    updated = dict(existing)
    updated[profile_name] = profile
    # Keep the document's existing default unless this is the first profile.
    current_default = _default_of(profile_path) if existing else ""
    default_name = current_default or profile_name
    try:
        save_profiles(profile_path, updated, default_name)
    except (OSError, ValueError, VersionError) as exc:
        console.error(f"cannot write {profile_path}: {exc}")
        return EXIT_PROFILE
    console.result(f"wrote profile {profile_name!r} to {profile_path}")

    if check_remote:
        console.status("querying the remote version ...")
        try:
            remote = resolve_remote_version(profile, timeout=15.0, attempts=1)
        except (VersionError, ValueError) as exc:
            console.error(f"remote lookup failed: {exc}")
            console.warning(
                f"profile {profile_name!r} was already saved to {profile_path}; "
                "the remote lookup failure does not affect it"
            )
            return EXIT_VERSION
        console.result(f"resource version: {remote}")

    return 0


def _load_existing_profiles(
    profile_path: str,
    console: Console,
) -> dict[str, VersionProfile] | None:
    """Read the profile document, treating a missing file as empty.

    Args:
        profile_path: Profile document to read.
        console: Sink for diagnostics.

    Returns:
        The stored profiles, or ``None`` when the document is unreadable.
    """
    path = Path(profile_path)
    if not path.exists():
        return {}
    try:
        profiles, _default = load_profiles(path)
    except (OSError, ValueError, VersionError) as exc:
        console.error(f"cannot read {profile_path}: {exc}")
        return None
    return dict(profiles)


def _default_of(profile_path: str) -> str:
    """Return the document's current default profile name, or an empty string.

    Args:
        profile_path: Profile document to read.

    Returns:
        The stored default name, or ``""`` when it cannot be read.
    """
    try:
        _profiles, default_name = load_profiles(profile_path)
    except (OSError, ValueError, VersionError):
        return ""
    return default_name


def run_sync(
    output: str,
    profile: VersionProfile,
    console: Console,
    *,
    selection: Selection | None = None,
    jobs: int | None = None,
    force: bool = False,
    verify: bool = False,
    deep: bool = False,
    resource_version: str | None = None,
    connection: ConnectionOptions | None = None,
) -> int:
    """Resolve the remote version and synchronize into ``output``.

    The remote lookup happens once, then :func:`~prism_sync.sync.sync_if_needed`
    re-reads only the local marker: there is no second network round trip for
    the version.

    Args:
        output: Destination directory for the resources.
        profile: Version configuration used for the version query.
        console: Sink for all user-facing output.
        selection: Optional asset filter.
        jobs: Concurrent downloads; ``None`` keeps the library default.
        force: Re-download assets whose local file looks valid.
        verify: Re-check assets whose transformed size cannot be derived.
        deep: Re-hash existing files with SHA-256, so a corrupted file whose
            size is unchanged is detected and downloaded again.
        resource_version: Use this version directly and skip the gRPC lookup.
        connection: HTTP and gRPC overrides; ``None`` keeps the defaults.

    Returns:
        Process exit status: ``0`` when up to date or fully synced, ``4`` when
        the remote version cannot be resolved, ``5`` when the sync itself
        fails, ``6`` when some assets failed and ``130`` when interrupted.
    """
    console.debug(f"game version {profile.game_version!r}")
    console.debug(f"gRPC target {profile.target}")

    conn = connection if connection is not None else ConnectionOptions()
    if resource_version is not None:
        console.debug(f"using the supplied resource version {resource_version!r}")
    try:
        remote = resolve_remote_version(
            profile,
            resource_version=resource_version,
            **conn.version_kwargs(),  # type: ignore[arg-type]
        )
    except VersionError as exc:
        console.error(f"cannot resolve the remote version: {exc}")
        return EXIT_VERSION
    except ValueError as exc:
        console.error(f"invalid resource version: {exc}")
        return EXIT_USAGE
    console.debug(f"remote resource version {remote}")
    if selection is not None and selection.active:
        console.debug(f"selection {selection.to_dict()}")
    console.debug(f"jobs {jobs if jobs is not None else 'default'}")

    outcome: SyncOutcome | None = None
    try:
        with HttpClient(**conn.client_kwargs()) as client:  # type: ignore[arg-type]
            console.status(f"synchronizing into {output}")
            options: dict[str, object] = {
                "game_version": profile.game_version,
                "output": Path(output),
                "selection": selection,
                "force": force,
                "verify": verify,
                "deep": deep,
                "on_progress": console.progress,
            }
            if jobs is not None:
                options["jobs"] = jobs
            outcome = sync_if_needed(client, remote, **options)  # type: ignore[arg-type]
    except KeyboardInterrupt:
        console.error("interrupted; partial downloads were kept for resuming")
        return EXIT_INTERRUPTED
    except UnsupportedResourceType as exc:
        # The catalog uses a numeric type this build does not know.  Upgrading
        # (or retrying) cannot help; the message has to say so.
        console.error(
            f"the catalog uses an unsupported resource type ({exc.value}); "
            "this build cannot download it"
        )
        return EXIT_SYNC
    except CatalogError as exc:
        console.error(f"the resource catalog is unusable: {exc}")
        return EXIT_SYNC
    except OSError as exc:
        # Disk full, permissions, read-only volume: a different fix than a
        # network or protocol problem, so name it.
        console.error(f"cannot write to the output directory: {exc}")
        return EXIT_SYNC
    except Exception as exc:
        console.error(f"synchronization failed: {exc}")
        return EXIT_SYNC

    return _report(outcome, console)


def _report(outcome: SyncOutcome, console: Console) -> int:
    """Print a summary of ``outcome`` and map it onto an exit code."""
    check = outcome.check
    if outcome.result is None:
        console.result(
            f"already up to date (remote version {check.remote_resource_version}, "
            f"reason: {check.reason})"
        )
        return 0

    result = outcome.result
    console.result(
        f"downloaded {result.downloaded}, skipped {result.skipped}, "
        f"failed {result.failed}, resumed {result.resumed} "
        f"({result.catalog_count} catalogs, "
        f"{result.total_asset_count} assets in catalog)"
    )
    if result.failed:
        console.error(f"{result.failed} asset(s) failed to download")
        return EXIT_PARTIAL
    if not outcome.marker_written:
        console.error("the run was incomplete; the version marker was not updated")
        return EXIT_PARTIAL
    return 0


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface.

    Args:
        argv: Argument list to parse; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit status, documented in the module docstring and by the
        ``EXIT_*`` constants.
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        # No arguments: offer a menu on an interactive terminal, but keep the
        # old help-on-stderr behaviour for scripts and pipelines.
        if _is_tty(sys.stdin):
            return run_menu()
        parser.print_help(sys.stderr)
        return EXIT_USAGE

    if args.command == "profile":
        if args.profile_command is None:
            parser.print_help(sys.stderr)
            return EXIT_USAGE

        if args.profile_command == "add":
            console = Console(command="profile add")
            return run_profile_add(
                console,
                profile_path=args.profile,
                name=args.name,
                game_version=args.game_version,
                version_hash=args.version_hash,
                replace=args.replace,
                assume_yes=args.yes,
            )

        if args.profile_command != "import-device":
            parser.print_help(sys.stderr)
            return EXIT_USAGE
        console = Console(command="profile import-device")
        return run_profile_import(
            console,
            profile_path=args.profile,
            name=args.name,
            extractor=_extractor_argv(args),
            timeout=args.timeout,
            replace=args.replace,
            assume_yes=args.yes,
            check_remote=args.check_remote,
        )

    if args.command == "sync":
        console = Console(quiet=args.quiet, verbose=args.verbose)
        console.debug(f"profile {args.profile!r}, profile name {args.profile_name!r}")

        try:
            selection = build_selection(args)
        except ValueError as exc:
            console.error(f"invalid filter: {exc}")
            return EXIT_USAGE

        if jobs_error := _validate_jobs(args.jobs):
            console.error(jobs_error)
            return EXIT_USAGE

        connection = ConnectionOptions(
            base_url=args.base_url,
            connect_timeout=args.connect_timeout,
            read_timeout=args.read_timeout,
            retries=args.retries,
            no_proxy=args.no_proxy,
            grpc_timeout=args.grpc_timeout,
            grpc_attempts=args.grpc_attempts,
        )
        if connection_error := validate_connection(connection):
            console.error(connection_error)
            return EXIT_USAGE
        if insecure := _insecure_base_url_warning(connection):
            console.warning(insecure)

        # Every command below downloads nothing, so requiring `--all` (which
        # means "yes, fetch the whole catalog") would only confuse: a user who
        # wants to see the size of a full sync is told to confirm one.
        read_only = args.check or args.list_types or args.dry_run
        if not selection.active and not args.all and not read_only:
            console.error(
                "no filter given: this would synchronize the entire catalog, "
                "which is very large; pass --types/--max-size/--include/"
                "--exclude to narrow it down, or --all to confirm"
            )
            return EXIT_USAGE

        if args.resource_version is not None:
            profile = _profile_for_explicit_version(args, console)
            if profile is None:
                return EXIT_PROFILE
        else:
            try:
                profile = select_profile(
                    args.profile, args.profile_name, console=console
                )
            except ProfileSelectionError as exc:
                console.error(str(exc))
                return EXIT_PROFILE

        if args.check and args.list_types:
            console.error("--check and --list-types cannot be combined")
            return EXIT_USAGE

        if args.dry_run and (args.check or args.list_types):
            other = "--check" if args.check else "--list-types"
            console.error(f"--dry-run cannot be combined with {other}")
            return EXIT_USAGE

        if args.check or args.list_types:
            problem = _read_only_conflict(args)
            if problem is not None:
                console.error(problem)
                return EXIT_USAGE

        if args.dry_run:
            return run_dry_run(
                args.output,
                profile,
                console,
                selection=selection,
                force=args.force,
                verify=args.verify,
                deep=args.deep,
                resource_version=args.resource_version,
                connection=connection,
            )

        if args.check:
            return run_check(
                args.output,
                profile,
                console,
                selection=selection,
                resource_version=args.resource_version,
                connection=connection,
            )

        if args.list_types:
            return run_list_types(
                args.output,
                profile,
                console,
                selection=selection,
                resource_version=args.resource_version,
                connection=connection,
            )

        return run_sync(
            args.output,
            profile,
            console,
            selection=selection,
            jobs=args.jobs,
            force=args.force,
            verify=args.verify,
            deep=args.deep,
            resource_version=args.resource_version,
            connection=connection,
        )

    parser.print_help(sys.stderr)  # pragma: no cover - argparse rejects these
    return EXIT_USAGE


if __name__ == "__main__":  # pragma: no cover - manual invocation
    raise SystemExit(main())
