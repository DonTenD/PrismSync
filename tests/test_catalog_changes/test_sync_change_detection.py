"""Tests for sync change detection.

These tests verify that sync correctly detects and handles:
- Added resources
- Modified resources
- Removed resources
- Multiple changes simultaneously
"""

from __future__ import annotations

from pathlib import Path

from prism_sync import HttpClient, sync_if_needed
from prism_sync.state import SyncStateStore
from tests.helpers.catalog_builder import (
    SpecEntry,
    SyntheticCatalog,
    build_version,
    root_crc,
)
from tests.helpers.local_http_server import Route, serve


class TestSyncChangeDetection:
    """Tests for sync change detection."""

    def _build_catalog(
        self,
        game_version: str,
        simple: str,
        entries: list[SpecEntry],
        catalog_checksum: int = 0x1111,
    ) -> tuple[SyntheticCatalog, str, dict[str, Route]]:
        """Build a catalog with given entries."""
        catalog = SyntheticCatalog(game_version=game_version, simple=simple)

        _name, size = catalog.add_catalog(
            checksum=catalog_checksum,
            label_crc=root_crc(game_version, simple),
            seed=0,
            entries=entries,
            types=["raw"],
        )
        version = build_version(catalog_checksum, size, 0, simple)

        routes = {}
        for path, blob in catalog.files.items():
            routes[path] = Route(body=blob)

        for entry in entries:
            payload = b"x" * entry.size
            routes[f"/r/{entry.real_name()[:2]}/{entry.real_name()}"] = Route(
                body=payload
            )

        return catalog, version, routes

    def test_sync_detects_added_resources(self, tmp_path: Path) -> None:
        """Test that sync detects and downloads added resources."""
        # Build v1 with A, B
        entries_v1 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
        ]
        _, v1_version, v1_routes = self._build_catalog("1.0", "v1", entries_v1)

        # Build v2 with A, B, C (C is new)
        entries_v2 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
            SpecEntry("asset-c", "raw", 64, 300, 0xC3C3),
        ]
        _, v2_version, v2_routes = self._build_catalog("2.0", "v2", entries_v2)

        # Merge routes
        routes = {**v1_routes, **v2_routes}

        # Sync v1 first
        output = tmp_path / "sync"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version="1.0",
                output=output,
            )

        # Verify v1 files
        assert (output / "root" / "asset-a.raw").exists()
        assert (output / "root" / "asset-b.raw").exists()
        assert not (output / "root" / "asset-c.raw").exists()

        # Sync v2 (should detect added resource C)
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            outcome = sync_if_needed(
                client,
                v2_version,
                game_version="2.0",
                output=output,
            )

        assert outcome.result is not None
        assert outcome.result.downloaded == 1  # Only C is new
        assert (output / "root" / "asset-c.raw").exists()

    def test_sync_detects_modified_resources(self, tmp_path: Path) -> None:
        """Test that sync detects and re-downloads modified resources."""
        # Build v1 with A, B
        entries_v1 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
        ]
        _, v1_version, v1_routes = self._build_catalog("1.0", "v1", entries_v1)

        # Build v2 with A (modified), B
        entries_v2 = [
            SpecEntry("asset-a", "raw", 64, 150, 0xA2A2),  # Modified
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
        ]
        _, v2_version, v2_routes = self._build_catalog("2.0", "v2", entries_v2)

        routes = {**v1_routes, **v2_routes}

        # Sync v1
        output = tmp_path / "sync"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version="1.0",
                output=output,
            )

        # Verify v1 asset-a size
        assert (output / "root" / "asset-a.raw").stat().st_size == 100

        # Sync v2 (should detect modified A)
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            outcome = sync_if_needed(
                client,
                v2_version,
                game_version="2.0",
                output=output,
            )

        assert outcome.result is not None
        # A should be re-downloaded, B should be skipped
        assert outcome.result.downloaded >= 1

        # Verify v2 asset-a size
        assert (output / "root" / "asset-a.raw").stat().st_size == 150

    def test_sync_detects_removed_resources(self, tmp_path: Path) -> None:
        """Test that sync detects removed resources in state."""
        # Build v1 with A, B, C
        entries_v1 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
            SpecEntry("asset-c", "raw", 64, 300, 0xC3C3),
        ]
        _, v1_version, v1_routes = self._build_catalog("1.0", "v1", entries_v1)

        # Build v2 with A, B (C removed)
        entries_v2 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
        ]
        _, v2_version, v2_routes = self._build_catalog(
            "2.0", "v2", entries_v2, catalog_checksum=0x2222
        )

        routes = {**v1_routes, **v2_routes}

        # Sync v1
        output = tmp_path / "sync"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version="1.0",
                output=output,
            )

        # Verify v1 state has C
        state = SyncStateStore(output / "sync-state.json").load()
        assert "root/asset-c.raw" in state["files"]

        # Sync v2 (C is removed from catalog)
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v2_version,
                game_version="2.0",
                output=output,
            )

        # Verify state no longer has C
        state = SyncStateStore(output / "sync-state.json").load()
        assert "root/asset-c.raw" not in state["files"]

    def test_sync_skips_unchanged_resources(self, tmp_path: Path) -> None:
        """Test that sync skips unchanged resources."""
        # Build v1 with A, B
        entries_v1 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
        ]
        _, v1_version, v1_routes = self._build_catalog("1.0", "v1", entries_v1)

        # Build v2 with same A, B - use same simple version
        entries_v2 = [
            SpecEntry("asset-a", "raw", 64, 100, 0xA1A1),
            SpecEntry("asset-b", "raw", 64, 200, 0xB2B2),
        ]
        _, v2_version, v2_routes = self._build_catalog(
            "1.0", "v1", entries_v2, catalog_checksum=0x1111
        )

        routes = {**v1_routes, **v2_routes}

        # Sync v1
        output = tmp_path / "sync"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version="1.0",
                output=output,
            )

        # Sync v2 with same game_version (should skip all)
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            outcome = sync_if_needed(
                client,
                v2_version,
                game_version="1.0",  # Same as v1 to avoid version change
                output=output,
            )

        # Should skip all since nothing changed
        assert outcome.result is None  # Up to date, no sync needed
