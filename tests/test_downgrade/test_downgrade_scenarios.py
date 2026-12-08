"""Tests for version downgrade scenarios.

These tests verify that downgrading from a newer version to an older version
correctly handles:
- Resources added in the newer version
- Resources modified in the newer version
- Resources removed in the newer version
- State consistency after downgrade
"""

from __future__ import annotations

from pathlib import Path

from prism_sync import HttpClient, sync_if_needed
from prism_sync.state import SyncStateStore
from prism_sync.version import read_local_version
from tests.helpers.catalog_builder import (
    SpecEntry,
    SyntheticCatalog,
    build_version,
    root_crc,
)
from tests.helpers.local_http_server import Route, serve

# Test constants
GAME_VERSION_V1 = "1.0.0"
GAME_VERSION_V2 = "2.0.0"
SIMPLE_V1 = "v1-simple"
SIMPLE_V2 = "v2-simple"
TYPES = ["catalog", "raw"]


class TestDowngradeScenarios:
    """Test suite for version downgrade scenarios."""

    def _build_v1_catalog(self) -> tuple[SyntheticCatalog, str, dict[str, Route]]:
        """Build version 1.0 catalog with assets A and B."""
        catalog = SyntheticCatalog(game_version=GAME_VERSION_V1, simple=SIMPLE_V1)

        asset_a = SpecEntry(
            label="asset-a",
            type_name="raw",
            resource_type=64,  # RawPlain
            size=100,
            checksum=0xA1A1,
        )
        asset_b = SpecEntry(
            label="asset-b",
            type_name="raw",
            resource_type=64,
            size=200,
            checksum=0xB2B2,
        )

        _v1_name, v1_size = catalog.add_catalog(
            checksum=0x1111,
            label_crc=root_crc(GAME_VERSION_V1, SIMPLE_V1),
            seed=0,
            entries=[asset_a, asset_b],
            types=TYPES,
        )
        v1_version = build_version(0x1111, v1_size, 0, SIMPLE_V1)

        routes = {}
        for path, blob in catalog.files.items():
            routes[path] = Route(body=blob)

        # Add asset payloads - must match exact sizes
        payloads = {
            asset_a.real_name(): b"A" * 100,  # 100 bytes
            asset_b.real_name(): b"B" * 200,  # 200 bytes
        }
        for name, payload in payloads.items():
            routes[f"/r/{name[:2]}/{name}"] = Route(body=payload)

        return catalog, v1_version, routes

    def _build_v2_catalog(self) -> tuple[SyntheticCatalog, str, dict[str, Route]]:
        """Build version 2.0 catalog with assets A (modified), B, and C (new)."""
        catalog = SyntheticCatalog(game_version=GAME_VERSION_V2, simple=SIMPLE_V2)

        asset_a_v2 = SpecEntry(
            label="asset-a",
            type_name="raw",
            resource_type=64,
            size=150,  # Modified size
            checksum=0xA2A2,  # Modified checksum
        )
        asset_b = SpecEntry(
            label="asset-b",
            type_name="raw",
            resource_type=64,
            size=200,  # Unchanged
            checksum=0xB2B2,
        )
        asset_c = SpecEntry(
            label="asset-c",
            type_name="raw",
            resource_type=64,
            size=300,  # New asset
            checksum=0xC3C3,
        )

        _v2_name, v2_size = catalog.add_catalog(
            checksum=0x2222,
            label_crc=root_crc(GAME_VERSION_V2, SIMPLE_V2),
            seed=0,
            entries=[asset_a_v2, asset_b, asset_c],
            types=TYPES,
        )
        v2_version = build_version(0x2222, v2_size, 0, SIMPLE_V2)

        routes = {}
        for path, blob in catalog.files.items():
            routes[path] = Route(body=blob)

        # Add asset payloads - must match exact sizes
        payloads = {
            asset_a_v2.real_name(): b"A" * 150,  # 150 bytes
            asset_b.real_name(): b"B" * 200,  # 200 bytes
            asset_c.real_name(): b"C" * 300,  # 300 bytes
        }
        for name, payload in payloads.items():
            routes[f"/r/{name[:2]}/{name}"] = Route(body=payload)

        return catalog, v2_version, routes

    def test_downgrade_removes_new_resources(self, tmp_path: Path) -> None:
        """Test that resources added in newer version are removed on downgrade."""
        _, v1_version, v1_routes = self._build_v1_catalog()
        _, v2_version, v2_routes = self._build_v2_catalog()

        # Merge routes for both versions
        routes = {**v1_routes, **v2_routes}

        # First sync v2.0
        output_v2 = tmp_path / "v2"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            outcome_v2 = sync_if_needed(
                client,
                v2_version,
                game_version=GAME_VERSION_V2,
                output=output_v2,
            )

        assert outcome_v2.marker_written is True
        assert outcome_v2.result is not None
        assert outcome_v2.result.downloaded == 3

        # Verify v2.0 files exist
        assert (output_v2 / "root" / "asset-a.raw").exists()
        assert (output_v2 / "root" / "asset-b.raw").exists()
        assert (output_v2 / "root" / "asset-c.raw").exists()

        # Downgrade to v1.0
        output_v1 = tmp_path / "v1"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            outcome_v1 = sync_if_needed(
                client,
                v1_version,
                game_version=GAME_VERSION_V1,
                output=output_v1,
            )

        assert outcome_v1.marker_written is True
        assert outcome_v1.result is not None
        assert outcome_v1.result.downloaded == 2  # Only A and B

        # Verify: asset-c should NOT exist in v1
        assert (output_v1 / "root" / "asset-a.raw").exists()
        assert (output_v1 / "root" / "asset-b.raw").exists()
        assert not (output_v1 / "root" / "asset-c.raw").exists()

        # Verify state consistency
        state = SyncStateStore(output_v1 / "sync-state.json").load()
        assert "root/asset-a.raw" in state["files"]
        assert "root/asset-b.raw" in state["files"]
        assert "root/asset-c.raw" not in state["files"]

    def test_downgrade_replaces_modified_resources(self, tmp_path: Path) -> None:
        """Test that modified resources are replaced with older versions."""
        _, v1_version, v1_routes = self._build_v1_catalog()
        _, v2_version, v2_routes = self._build_v2_catalog()

        # Merge routes
        routes = {**v1_routes, **v2_routes}

        # First sync v2.0
        output_v2 = tmp_path / "v2"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v2_version,
                game_version=GAME_VERSION_V2,
                output=output_v2,
            )

        # Verify v2.0 asset-a content
        asset_a_v2_content = (output_v2 / "root" / "asset-a.raw").read_bytes()
        assert len(asset_a_v2_content) == 150
        assert asset_a_v2_content == b"A" * 150

        # Downgrade to v1.0
        output_v1 = tmp_path / "v1"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version=GAME_VERSION_V1,
                output=output_v1,
            )

        # Verify: asset-a should be v1 version (100 bytes)
        asset_a_v1_content = (output_v1 / "root" / "asset-a.raw").read_bytes()
        assert len(asset_a_v1_content) == 100
        assert asset_a_v1_content == b"A" * 100

        # Verify state consistency
        state = SyncStateStore(output_v1 / "sync-state.json").load()
        assert state["files"]["root/asset-a.raw"]["size"] == 100

    def test_downgrade_restores_removed_resources(self, tmp_path: Path) -> None:
        """Test that resources removed in newer version are restored."""
        # Build v1 with A, B, C
        catalog_v1 = SyntheticCatalog(game_version=GAME_VERSION_V1, simple=SIMPLE_V1)
        asset_a = SpecEntry("asset-a", "raw", 64, 100, 0xA1A1)
        asset_b = SpecEntry("asset-b", "raw", 64, 200, 0xB2B2)
        asset_c = SpecEntry("asset-c", "raw", 64, 300, 0xC3C3)

        _v1_name, v1_size = catalog_v1.add_catalog(
            checksum=0x1111,
            label_crc=root_crc(GAME_VERSION_V1, SIMPLE_V1),
            seed=0,
            entries=[asset_a, asset_b, asset_c],
            types=TYPES,
        )
        v1_version = build_version(0x1111, v1_size, 0, SIMPLE_V1)

        # Build v2 with A, B (C removed)
        catalog_v2 = SyntheticCatalog(game_version=GAME_VERSION_V2, simple=SIMPLE_V2)
        asset_a_v2 = SpecEntry("asset-a", "raw", 64, 150, 0xA2A2)
        asset_b_v2 = SpecEntry("asset-b", "raw", 64, 200, 0xB2B2)

        _v2_name, v2_size = catalog_v2.add_catalog(
            checksum=0x2222,
            label_crc=root_crc(GAME_VERSION_V2, SIMPLE_V2),
            seed=0,
            entries=[asset_a_v2, asset_b_v2],
            types=TYPES,
        )
        v2_version = build_version(0x2222, v2_size, 0, SIMPLE_V2)

        # Build routes
        routes = {}
        for path, blob in catalog_v1.files.items():
            routes[path] = Route(body=blob)
        for path, blob in catalog_v2.files.items():
            routes[path] = Route(body=blob)

        payloads = {
            asset_a.real_name(): b"A" * 100,
            asset_b.real_name(): b"B" * 200,
            asset_c.real_name(): b"C" * 300,
            asset_a_v2.real_name(): b"A" * 150,
            asset_b_v2.real_name(): b"B" * 200,
        }
        for name, payload in payloads.items():
            routes[f"/r/{name[:2]}/{name}"] = Route(body=payload)

        # Sync v2.0 (C is removed)
        output_v2 = tmp_path / "v2"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v2_version,
                game_version=GAME_VERSION_V2,
                output=output_v2,
            )

        # Verify C does not exist in v2
        assert not (output_v2 / "root" / "asset-c.raw").exists()

        # Downgrade to v1.0 (C should be restored)
        output_v1 = tmp_path / "v1"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version=GAME_VERSION_V1,
                output=output_v1,
            )

        # Verify: asset-c should exist in v1
        assert (output_v1 / "root" / "asset-c.raw").exists()
        assert (output_v1 / "root" / "asset-c.raw").read_bytes() == b"C" * 300

    def test_downgrade_preserves_unchanged_resources(self, tmp_path: Path) -> None:
        """Test that unchanged resources are preserved."""
        _, v1_version, v1_routes = self._build_v1_catalog()
        _, v2_version, v2_routes = self._build_v2_catalog()

        routes = {**v1_routes, **v2_routes}

        # Sync v2.0
        output_v2 = tmp_path / "v2"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v2_version,
                game_version=GAME_VERSION_V2,
                output=output_v2,
            )

        # Downgrade to v1.0
        output_v1 = tmp_path / "v1"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version=GAME_VERSION_V1,
                output=output_v1,
            )

        # Verify: asset-b (unchanged) should exist and have correct content
        assert (output_v1 / "root" / "asset-b.raw").exists()
        content = (output_v1 / "root" / "asset-b.raw").read_bytes()
        assert len(content) == 200
        assert content == b"B" * 200

    def test_downgrade_state_consistency(self, tmp_path: Path) -> None:
        """Test that state is consistent after downgrade."""
        _, v1_version, v1_routes = self._build_v1_catalog()
        _, v2_version, v2_routes = self._build_v2_catalog()

        routes = {**v1_routes, **v2_routes}

        # Sync v2.0
        output_v2 = tmp_path / "v2"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v2_version,
                game_version=GAME_VERSION_V2,
                output=output_v2,
            )

        # Verify v2.0 state
        state_v2 = SyncStateStore(output_v2 / "sync-state.json").load()
        assert state_v2["resourceVersion"] == v2_version
        assert state_v2["gameVersion"] == GAME_VERSION_V2
        assert len(state_v2["files"]) == 3

        # Downgrade to v1.0
        output_v1 = tmp_path / "v1"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            sync_if_needed(
                client,
                v1_version,
                game_version=GAME_VERSION_V1,
                output=output_v1,
            )

        # Verify v1.0 state
        state_v1 = SyncStateStore(output_v1 / "sync-state.json").load()
        assert state_v1["resourceVersion"] == v1_version
        assert state_v1["gameVersion"] == GAME_VERSION_V1
        assert len(state_v1["files"]) == 2  # Only A and B

        # Verify version marker
        marker = read_local_version(output_v1)
        assert marker is not None
        assert marker.resource_version == v1_version
        assert marker.game_version == GAME_VERSION_V1
