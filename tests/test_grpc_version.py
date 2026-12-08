"""Tests for the gRPC ``GetVersion`` call.

The real channel is replaced by a fake one that records the call and returns
scripted metadata.  Nothing here opens a socket, so the suite stays offline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import grpc
import pytest

import prism_sync.version as version_module
from prism_sync.models import VersionProfile
from prism_sync.version import (
    VersionError,
    extract_resource_version,
    fetch_resource_version,
)

FULL_VERSION = "20006500@Y/Hfn4F3ipto1cz9Xl5Djro="
PROFILE = VersionProfile(game_version="2.20.0", version_hash="a" * 40)


class FakeRpcError(grpc.RpcError):  # type: ignore[misc]
    """Minimal ``RpcError`` carrying the two fields the code logs."""

    def __init__(self, code: str, details: str) -> None:
        self._code = code
        self._details = details

    def code(self) -> str:
        return self._code

    def details(self) -> str:
        return self._details


@dataclass
class _Call:
    metadata: list[tuple[str, str]]

    def initial_metadata(self) -> list[tuple[str, str]]:
        return self.metadata


class _Unary:
    def __init__(self, outcome: Any) -> None:
        self._outcome = outcome
        self.kwargs: dict[str, Any] = {}

    def with_call(
        self, request: bytes, *, metadata: Any = None, timeout: float = 0
    ) -> tuple[bytes, _Call]:
        self.kwargs = {"request": request, "metadata": metadata, "timeout": timeout}
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return b"", _Call(self._outcome)


class _Channel:
    def __init__(self, unary: _Unary) -> None:
        self.unary = unary
        self.method_path: str | None = None

    def __enter__(self) -> _Channel:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def unary_unary(self, path: str, **kwargs: Any) -> _Unary:
        self.method_path = path
        # The serialisers must be accepted and stay wired.
        assert kwargs["request_serializer"](b"")
        assert kwargs["response_deserializer"] is version_module.deserialize_response
        return self.unary


def _install(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> _Channel:
    unary = _Unary(outcome)
    channel = _Channel(unary)
    monkeypatch.setattr(
        "prism_sync.version.grpc.secure_channel", lambda *a, **k: channel
    )
    monkeypatch.setattr("prism_sync.version.grpc.ssl_channel_credentials", lambda: None)
    monkeypatch.setattr("prism_sync.version.time.sleep", lambda _s: None)
    return channel


class TestExtractResourceVersion:
    def test_tuple_metadata(self) -> None:
        """gRPC returns ``(key, value)`` tuples in tests and simulations."""
        assert extract_resource_version([("x-resource-version", FULL_VERSION)]) == (
            FULL_VERSION
        )

    def test_object_metadata(self) -> None:
        """Real channels expose ``.key``/``.value`` attributes."""

        class Item:
            key = "x-resource-version"
            value = FULL_VERSION

        assert extract_resource_version([Item()]) == FULL_VERSION

    def test_bytes_are_decoded(self) -> None:
        """Binary metadata is decoded instead of being dropped."""
        item = (b"x-resource-version", FULL_VERSION.encode())
        assert extract_resource_version([item]) == FULL_VERSION

    def test_key_lookup_is_case_insensitive(self) -> None:
        """HTTP/2 lower-cases headers, but do not depend on it."""
        assert extract_resource_version([("X-Resource-Version", FULL_VERSION)]) == (
            FULL_VERSION
        )

    def test_missing_returns_none(self) -> None:
        assert extract_resource_version([("server", "nginx")]) is None

    def test_malformed_items_are_skipped(self) -> None:
        """An unexpected object shape must not raise."""
        assert extract_resource_version([object(), ("only-one",), "text"]) is None


class TestFetchResourceVersion:
    def test_success_returns_the_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A well-formed answer is returned and validated."""
        channel = _install(monkeypatch, [("x-resource-version", FULL_VERSION)])

        assert fetch_resource_version(PROFILE) == FULL_VERSION
        assert channel.method_path == version_module.METHOD_PATH

    def test_metadata_and_timeout_reach_the_server(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The profile headers and timeout are forwarded unchanged."""
        channel = _install(monkeypatch, [("x-resource-version", FULL_VERSION)])

        fetch_resource_version(PROFILE, timeout=7.5)

        metadata = dict(channel.unary.kwargs["metadata"])
        assert metadata["x-application-version"] == "2.20.0"
        assert metadata["x-version-hash"] == "a" * 40
        assert channel.unary.kwargs["timeout"] == 7.5

    def test_missing_header_is_reported(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A response without ``x-resource-version`` is a version error."""
        _install(monkeypatch, [("server", "nginx")])

        with pytest.raises(VersionError, match="x-resource-version was not present"):
            fetch_resource_version(PROFILE, attempts=1)

    def test_simple_version_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Only the simple version usually means the profile headers are stale."""
        _install(monkeypatch, [("x-resource-version", "20006500")])

        with pytest.raises(VersionError, match="only the simple version"):
            fetch_resource_version(PROFILE, attempts=1)

    def test_invalid_full_version_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A version that does not decode is not returned to the caller."""
        _install(monkeypatch, [("x-resource-version", "1@not-base64!!")])

        with pytest.raises(VersionError, match="GetVersion failed"):
            fetch_resource_version(PROFILE, attempts=1)

    def test_rpc_errors_are_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Every attempt is made before failing, and sleeps are honoured."""
        sleeps: list[float] = []
        _install(monkeypatch, FakeRpcError("UNAVAILABLE", "try later"))
        monkeypatch.setattr("prism_sync.version.time.sleep", sleeps.append)

        with pytest.raises(VersionError, match="2 attempt"):
            fetch_resource_version(PROFILE, attempts=2, retry_delay=0.25)

        assert sleeps == [0.25]

    def test_network_errors_are_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``OSError``/``TimeoutError`` follow the same retry path."""
        sleeps: list[float] = []
        _install(monkeypatch, TimeoutError("slow"))
        monkeypatch.setattr("prism_sync.version.time.sleep", sleeps.append)

        with pytest.raises(VersionError, match="3 attempt"):
            fetch_resource_version(PROFILE, attempts=3, retry_delay=1.0)

        assert sleeps == [1.0, 1.0]

    def test_recovers_on_a_later_attempt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A transient failure must not abort the whole lookup."""
        outcomes = [
            FakeRpcError("UNAVAILABLE", "boom"),
            [("x-resource-version", FULL_VERSION)],
        ]

        def fake_channel(*args: Any, **kwargs: Any) -> _Channel:
            return _Channel(_Unary(outcomes.pop(0)))

        monkeypatch.setattr("prism_sync.version.grpc.secure_channel", fake_channel)
        monkeypatch.setattr(
            "prism_sync.version.grpc.ssl_channel_credentials", lambda: None
        )
        monkeypatch.setattr("prism_sync.version.time.sleep", lambda _s: None)

        assert fetch_resource_version(PROFILE, attempts=2) == FULL_VERSION

    def test_zero_attempts_is_rejected(self) -> None:
        """The retry loop needs at least one attempt."""
        with pytest.raises(ValueError, match="attempts must be at least 1"):
            fetch_resource_version(PROFILE, attempts=0)

    def test_invalid_hash_hint_points_at_a_real_command(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The stale-profile hint must name the shipped CLI."""
        _install(monkeypatch, FakeRpcError("INTERNAL", "invalid version hash"))

        with pytest.raises(VersionError) as excinfo:
            fetch_resource_version(PROFILE, attempts=1)

        assert "prism-sync profile add" in str(excinfo.value)
