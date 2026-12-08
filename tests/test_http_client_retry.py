"""Tests for retry, backoff and status classification in :mod:`prism_sync.http_client`.

``httpx.MockTransport`` answers every request in-process, so the retry loop is
exercised without a socket, a server or a real sleep.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

import prism_sync.http_client as http_client_module
from prism_sync.http_client import (
    DownloadError,
    HttpClient,
    NotFoundError,
    RangeNotSatisfiableError,
    RetryableHTTPError,
)

URL = "https://cdn.example/r/ab/abcdef"


def _client(handler: Any, *, retries: int = 2) -> tuple[HttpClient, list[str]]:
    """Build an ``HttpClient`` whose transport is ``handler``.

    Returns the client and a list that records every requested URL.

    Args:
        handler: ``httpx`` request handler returning a response.
        retries: Retry budget for the client.

    Returns:
        ``(client, calls)`` where ``calls`` grows with each attempt.
    """
    calls: list[str] = []
    transport = httpx.MockTransport(handler)
    client = HttpClient(retries=retries)
    client._client.close()
    client._client = httpx.Client(
        transport=transport,
        headers={"Accept-Encoding": "identity"},
        follow_redirects=True,
    )
    original = client._client.send

    def recording(request: httpx.Request, **kwargs: Any) -> httpx.Response:
        calls.append(str(request.url))
        return original(request, **kwargs)

    client._client.send = recording  # type: ignore[method-assign]
    return client, calls


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace ``time.sleep`` so backoff is observable and instant."""
    sleeps: list[float] = []
    monkeypatch.setattr("prism_sync.http_client.time.sleep", sleeps.append)
    return sleeps


class TestStatusClassification:
    def test_404_is_not_retried(self) -> None:
        """A missing object will stay missing; do not waste attempts."""
        client, calls = _client(lambda request: httpx.Response(404))
        with pytest.raises(NotFoundError):
            client.get_bytes(URL)
        assert len(calls) == 1

    def test_416_is_surfaced(self) -> None:
        """A rejected range is a hard error, not a retry case."""
        client, calls = _client(lambda request: httpx.Response(416))
        with pytest.raises(RangeNotSatisfiableError):
            client.get_bytes(URL)
        assert len(calls) == 1

    def test_other_4xx_is_not_retried(self) -> None:
        """400/403/451 are permanent for this client."""
        client, calls = _client(lambda request: httpx.Response(403))
        with pytest.raises(DownloadError, match="HTTP 403"):
            client.get_bytes(URL)
        assert len(calls) == 1

    @pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503, 504])
    def test_transient_statuses_are_retried(self, status: int) -> None:
        """Every status in the retry set is attempted until the budget ends."""
        client, calls = _client(lambda request: httpx.Response(status), retries=2)
        with pytest.raises(DownloadError):
            client.get_bytes(URL)
        assert len(calls) == 3


class TestBackoff:
    def test_retry_after_seconds_is_honoured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``Retry-After`` replaces the exponential delay."""
        sleeps: list[float] = []
        monkeypatch.setattr("prism_sync.http_client.time.sleep", sleeps.append)
        client, _calls = _client(
            lambda request: httpx.Response(429, headers={"Retry-After": "2"}),
            retries=1,
        )

        with pytest.raises(DownloadError):
            client.get_bytes(URL)

        assert len(sleeps) == 1
        # A small positive jitter is added so clients do not retry in lockstep.
        assert 2.0 <= sleeps[0] <= 2.25

    def test_invalid_retry_after_falls_back_to_backoff(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A non-numeric header is ignored rather than crashing."""
        sleeps: list[float] = []
        monkeypatch.setattr("prism_sync.http_client.time.sleep", sleeps.append)
        client, _calls = _client(
            lambda request: httpx.Response(503, headers={"Retry-After": "soon"}),
            retries=1,
        )

        with pytest.raises(DownloadError):
            client.get_bytes(URL)

        assert 0.5 <= sleeps[0] <= 0.75

    def test_delay_is_capped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A huge ``Retry-After`` must not stall the process."""
        sleeps: list[float] = []
        monkeypatch.setattr("prism_sync.http_client.time.sleep", sleeps.append)
        client, _calls = _client(
            lambda request: httpx.Response(429, headers={"Retry-After": "9999"}),
            retries=1,
        )

        with pytest.raises(DownloadError):
            client.get_bytes(URL)

        assert sleeps[0] <= 30.25

    def test_negative_retry_after_is_clamped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A negative header value must not sleep backwards."""
        sleeps: list[float] = []
        monkeypatch.setattr("prism_sync.http_client.time.sleep", sleeps.append)
        client, _calls = _client(
            lambda request: httpx.Response(429, headers={"Retry-After": "-5"}),
            retries=1,
        )

        with pytest.raises(DownloadError):
            client.get_bytes(URL)

        assert sleeps[0] >= 0.0


class TestTransportErrors:
    def test_transport_errors_are_retried(self) -> None:
        """Connection failures use the same budget as status failures."""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        client, calls = _client(handler, retries=2)
        with pytest.raises(DownloadError, match="failed to download"):
            client.get_bytes(URL)
        assert len(calls) == 3

    def test_recovery_after_transient_failure(self) -> None:
        """A later successful attempt returns its payload."""
        attempts = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            if attempts["count"] == 1:
                return httpx.Response(503)
            return httpx.Response(200, content=b"payload")

        client, _calls = _client(handler, retries=3)

        assert client.get_bytes(URL) == b"payload"

    def test_retries_can_be_overridden_per_call(self) -> None:
        """``retries=`` on the call wins over the client default."""
        client, calls = _client(lambda request: httpx.Response(500), retries=5)
        with pytest.raises(DownloadError):
            client.get_bytes(URL, retries=0)
        assert len(calls) == 1


class TestConditionalRequests:
    def test_304_returns_none_content(self) -> None:
        """``get_bytes_response`` reports 304 explicitly for cache revalidation."""
        client, _calls = _client(lambda request: httpx.Response(304))

        result = client.get_bytes_response(URL, headers={"If-None-Match": '"x"'})

        assert result.status_code == 304
        assert result.content is None

    def test_get_bytes_refuses_304(self) -> None:
        """A caller that needs bytes must not silently receive nothing."""
        client, _calls = _client(lambda request: httpx.Response(304))

        with pytest.raises(DownloadError, match="unexpected HTTP 304"):
            client.get_bytes(URL)


class TestStreaming:
    def test_stream_response_yields_chunks(self) -> None:
        """The stream helper forwards status and chunk data."""
        client, _calls = _client(
            lambda request: httpx.Response(
                200, content=b"abcdefgh", headers={"content-length": "8"}
            )
        )

        with client.stream_response(URL, chunk_size=4) as (response, chunks):
            assert response.status_code == 200
            assert b"".join(chunks) == b"abcdefgh"

    def test_stream_response_raises_for_404(self) -> None:
        """Status classification happens before the body is consumed."""
        client, _calls = _client(lambda request: httpx.Response(404))

        with pytest.raises(NotFoundError), client.stream_response(URL):
            pass


class TestRetryableHTTPError:
    def test_carries_status_and_retry_after(self) -> None:
        """The downloader reads both fields to decide how to back off."""
        error = RetryableHTTPError(429, 3.5)

        assert error.status_code == 429
        assert error.retry_after == 3.5
        assert "429" in str(error)


class TestBuildAssetUrl:
    def test_shards_by_first_two_characters(self) -> None:
        assert (
            http_client_module.build_asset_url("ABCDEF", "https://cdn.example")
            == "https://cdn.example/r/AB/ABCDEF"
        )

    def test_strips_a_trailing_slash(self) -> None:
        assert (
            http_client_module.build_asset_url("ABCDEF", "https://cdn.example/")
            == "https://cdn.example/r/AB/ABCDEF"
        )

    def test_rejects_short_names(self) -> None:
        with pytest.raises(ValueError, match="too short"):
            http_client_module.build_asset_url("A")
