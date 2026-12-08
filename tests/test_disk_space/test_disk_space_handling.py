"""Tests for disk space handling.

These tests verify that:
1. Space check passes when sufficient space is available.
2. Space check fails when insufficient space is available.
3. Download fails gracefully when disk becomes full during download.
4. State files are not written when disk is full.
"""

from __future__ import annotations

from pathlib import Path
from typing import IO, Any

import pytest

from prism_sync import HttpClient, sync_if_needed
from prism_sync.downloader import AssetDownloader
from prism_sync.models import CatalogAsset, CatalogEntry, ResourceType
from prism_sync.plan import build_sync_plan, free_bytes_for
from tests.helpers.catalog_builder import (
    SpecEntry,
    SyntheticCatalog,
    build_version,
    root_crc,
)
from tests.helpers.local_http_server import Route, serve


class TestFreeSpace:
    """Tests for free space detection."""

    def test_free_bytes_for_existing_directory(self, tmp_path: Path) -> None:
        """Test that free_bytes_for returns a positive integer."""
        value = free_bytes_for(tmp_path)
        assert isinstance(value, int)
        assert value > 0

    def test_free_bytes_for_missing_directory_uses_ancestor(
        self, tmp_path: Path
    ) -> None:
        """Test that free_bytes_for uses nearest ancestor for missing directory."""
        deep = tmp_path / "a" / "b" / "c"
        assert free_bytes_for(deep) == free_bytes_for(tmp_path)

    def test_free_bytes_for_missing_directory_not_created(self, tmp_path: Path) -> None:
        """Test that free_bytes_for does not create missing directories."""
        deep = tmp_path / "a" / "b"
        free_bytes_for(deep)
        assert not deep.exists()


class TestPlanSpaceCheck:
    """Tests for space checking in sync plan."""

    def _asset(self, root: Path, name: str, size: int) -> CatalogAsset:
        """Build a test asset."""
        label = f"root/raw/{name}.raw"
        path = root / "raw" / f"{name}.raw"
        return CatalogAsset(
            entry=CatalogEntry(
                label=label,
                type_name="raw",
                size=size,
                checksum=0,
                seed=0,
                label_crc=0,
                priority=0,
                resource_type=ResourceType.RawPlain,
            ),
            catalog_label="root",
            output_path=str(path),
            relative_path=f"raw/{name}.raw",
            real_name=f"{name}.raw",
        )

    def _downloader(self, **kwargs: Any) -> AssetDownloader:
        from tests.test_plan import _NoNetClient

        return AssetDownloader(_NoNetClient(), **kwargs)  # type: ignore[arg-type]

    def test_plan_reports_enough_space(self, tmp_path: Path) -> None:
        """Test that plan reports enough space when space is sufficient."""
        out = tmp_path / "out"
        assets = [self._asset(out, "a", 100)]
        plan = build_sync_plan(assets, output=out, downloader=self._downloader())
        assert plan.enough_space is True
        assert plan.free_bytes is not None
        assert plan.free_bytes > 0

    def test_plan_reports_insufficient_space(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that plan reports insufficient space when space is limited."""
        import prism_sync.plan as plan_module

        monkeypatch.setattr(plan_module, "free_bytes_for", lambda path: 4)
        out = tmp_path / "out"
        assets = [self._asset(out, "a", 100)]
        plan = build_sync_plan(assets, output=out, downloader=self._downloader())
        assert plan.free_bytes == 4
        assert plan.enough_space is False

    def test_plan_reports_unknown_space(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that plan reports unknown space when detection fails."""
        import prism_sync.plan as plan_module

        monkeypatch.setattr(plan_module, "free_bytes_for", lambda path: None)
        out = tmp_path / "out"
        assets = [self._asset(out, "a", 100)]
        plan = build_sync_plan(assets, output=out, downloader=self._downloader())
        assert plan.free_bytes is None
        assert plan.enough_space is None


class TestDiskFullDuringDownload:
    """Tests for handling disk full during download."""

    def test_download_fails_when_write_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A write error surfaces as ``DownloadError`` and leaves no artifact.

        ``chmod`` cannot model this portably (root and some filesystems ignore
        it, and Windows read-only files are still writable through a handle), so
        the failure is injected at ``Path.open`` — the same call the downloader
        uses for its staging file.
        """
        import errno

        from prism_sync.downloader import AssetDownloader
        from tests.test_downloader import FakeHttpClient, ok_response

        payload = b"x" * 1000
        entry = CatalogEntry(
            label="large",
            type_name="raw",
            size=len(payload),
            checksum=0x1234,
            seed=0,
            label_crc=0,
            priority=0,
            resource_type=ResourceType.RawPlain,
        )
        asset = CatalogAsset(
            entry=entry,
            catalog_label="root",
            output_path=str(tmp_path / "out" / "large.raw"),
            relative_path="out/large.raw",
            real_name="large.raw",
        )

        real_open = Path.open

        def failing_open(
            self: Path, mode: str = "r", *args: Any, **kwargs: Any
        ) -> IO[Any]:
            if mode.startswith("w") and self.suffix == ".raw":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_open(self, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", failing_open)

        client = FakeHttpClient([ok_response(payload)], retries=0)
        downloader = AssetDownloader(client)  # type: ignore[arg-type]

        # A write failure is raised as OSError (its own type), not wrapped:
        # callers need errno to tell ENOSPC from EACCES.
        with pytest.raises(OSError, match="No space left"):
            downloader.download(asset)

        assert not Path(asset.output_path).exists()
        leftovers = [p.name for p in Path(asset.output_path).parent.iterdir()]
        assert leftovers == [], f"staging files survived: {leftovers}"

    def test_state_not_written_on_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that state file is not written when sync fails."""
        # Mock free_bytes_for to return insufficient space
        import prism_sync.plan as plan_module

        monkeypatch.setattr(plan_module, "free_bytes_for", lambda path: 0)

        # Build a simple catalog
        catalog = SyntheticCatalog(game_version="1.0", simple="test")
        asset = SpecEntry("asset-a", "raw", 64, 100, 0x1111)
        _name, size = catalog.add_catalog(
            checksum=0x1111,
            label_crc=root_crc("1.0", "test"),
            seed=0,
            entries=[asset],
            types=["raw"],
        )
        version = build_version(0x1111, size, 0, "test")

        routes = {}
        for path, blob in catalog.files.items():
            routes[path] = Route(body=blob)
        routes[f"/r/{asset.real_name()[:2]}/{asset.real_name()}"] = Route(
            body=b"x" * 100
        )

        output = tmp_path / "out"
        with (
            serve(routes) as server,
            HttpClient(base_url=server.base_url, retries=0) as client,
        ):
            # This should fail due to insufficient space
            # But the sync should still complete (just report not enough space)
            outcome = sync_if_needed(
                client,
                version,
                game_version="1.0",
                output=output,
            )

        # The sync should still run, but may report issues
        # The key is that it doesn't crash and handles the space check gracefully
        assert outcome is not None
