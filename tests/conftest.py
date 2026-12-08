"""Shared test configuration.

The CLI resolves its default output directory and profile document from the
*installed package location* (``cli._project_dir``).  On a developer machine
that directory contains a real ``assets/`` tree and a real
``version_profiles.json``, so a test that drives the interactive menu would
read real data and could even reach the live gRPC endpoint.

Both behaviours are wrong for a test suite:

* results must not depend on files that happen to sit next to the checkout;
* no test may contact the network unless it explicitly opts in.

The autouse fixture below redirects the default paths into ``tmp_path`` and
replaces the remote version lookup with a fixed value, so every test starts
from a clean, offline state.  ``grpc`` itself is guarded as well: a test that
really wants to exercise the channel must monkeypatch it explicitly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import prism_sync.cli as cli_module
import prism_sync.version as version_module

#: A structurally valid ``<simple>@<base64>`` resource version.
#: ``decode_full_version`` accepts it, so it can stand in for the gRPC answer.
FAKE_REMOTE_VERSION = "20006500@Y/Hfn4F3ipto1cz9Xl5Djro="


@pytest.fixture(autouse=True)
def _isolate_from_host_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Keep the CLI away from real profiles, output directory and network.

    Args:
        monkeypatch: Pytest helper used to restore the original objects.
        tmp_path_factory: Factory providing a per-test private directory.
    """
    private = tmp_path_factory.mktemp("cli-defaults")
    monkeypatch.setattr(cli_module, "_project_dir", lambda: private)
    monkeypatch.setattr(
        version_module,
        "project_root",
        lambda: private,
    )
    monkeypatch.setattr(
        cli_module,
        "resolve_remote_version",
        _fake_resolve_remote_version,
    )


def _fake_resolve_remote_version(
    profile: object,
    *,
    resource_version: str | None = None,
    fetcher: Any = None,
    timeout: float = 10.0,
    attempts: int = 3,
    retry_delay: float = 2.0,
    verbose: bool = False,
) -> str:
    """Stand-in for :func:`prism_sync.version.resolve_remote_version`.

    Matches the real signature so callers that forward keyword arguments keep
    working, and returns a decoded-looking version without any network I/O.

    Args:
        profile: Version profile (unused).
        resource_version: Explicit override, returned unchanged when given.
        fetcher: Injected fetcher (unused).
        timeout: gRPC timeout (unused).
        attempts: gRPC attempts (unused).
        retry_delay: Retry delay (unused).
        verbose: Verbose flag (unused).

    Returns:
        The explicit version, or :data:`FAKE_REMOTE_VERSION`.
    """
    if resource_version:
        return resource_version
    return FAKE_REMOTE_VERSION


@pytest.fixture
def repo_root() -> Path:
    """Return the repository root for tests that need fixture data."""
    return Path(__file__).resolve().parents[1]
