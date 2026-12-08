"""Tests for catalog parsing."""

from __future__ import annotations

import struct

import pytest

from prism_sync.catalog import (
    CATALOG_MAGIC_NUMBER,
    CatalogFormatError,
    _as_i32,
    _check_count,
    _Reader,
    parse_catalog,
)


class TestReader:
    """Tests for _Reader class."""

    def test_u8(self) -> None:
        """Test reading unsigned 8-bit integer."""
        reader = _Reader(b"\x01\x02\x03")
        assert reader.u8() == 1
        assert reader.pos == 1

    def test_u16(self) -> None:
        """Test reading unsigned 16-bit big-endian integer."""
        reader = _Reader(b"\x00\x01\x00\x02")
        assert reader.u16() == 1
        assert reader.u16() == 2

    def test_u32(self) -> None:
        """Test reading unsigned 32-bit big-endian integer."""
        reader = _Reader(b"\x00\x00\x00\x01\x00\x00\x00\x02")
        assert reader.u32() == 1
        assert reader.u32() == 2

    def test_u64(self) -> None:
        """Test reading unsigned 64-bit big-endian integer."""
        reader = _Reader(
            b"\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x00\x02"
        )
        assert reader.u64() == 1
        assert reader.u64() == 2

    def test_varint(self) -> None:
        """Test reading varint."""
        reader = _Reader(b"\x01\x80\x01")
        assert reader.varint() == 1
        assert reader.varint() == 128

    def test_cstr(self) -> None:
        """Test reading C-style string."""
        reader = _Reader(b"hello\x00world\x00")
        assert reader.cstr() == "hello"
        assert reader.cstr() == "world"

    def test_cstr_unterminated(self) -> None:
        """Test reading unterminated string raises error."""
        reader = _Reader(b"hello")
        with pytest.raises(CatalogFormatError, match="unterminated string"):
            reader.cstr()

    def test_peek(self) -> None:
        """Test peeking at current byte."""
        reader = _Reader(b"\x01\x02")
        assert reader.peek() == 1
        reader.u8()
        assert reader.peek() == 2

    def test_peek_at_end(self) -> None:
        """Test peeking at end raises error."""
        reader = _Reader(b"\x01")
        reader.u8()
        with pytest.raises(CatalogFormatError, match="unexpected end of catalog"):
            reader.peek()

    def test_ensure_done(self) -> None:
        """Test ensure_done with complete data."""
        reader = _Reader(b"\x01")
        reader.u8()
        # Should not raise
        reader.ensure_done()

    def test_ensure_done_incomplete(self) -> None:
        """Test ensure_done with incomplete data raises error."""
        reader = _Reader(b"\x01\x02")
        reader.u8()
        with pytest.raises(CatalogFormatError, match="catalog parser stopped"):
            reader.ensure_done()

    def test_truncated_read(self) -> None:
        """Test reading beyond data raises error."""
        reader = _Reader(b"\x01")
        with pytest.raises(CatalogFormatError, match="truncated catalog"):
            reader.u16()


class TestCheckCount:
    """Tests for _check_count function."""

    def test_valid_count(self) -> None:
        """Test valid count."""
        assert _check_count(100, "test") == 100

    def test_negative_raises(self) -> None:
        """Test negative count raises error."""
        with pytest.raises(CatalogFormatError, match="is negative"):
            _check_count(-1, "test")

    def test_too_large_raises(self) -> None:
        """Test too large count raises error."""
        with pytest.raises(CatalogFormatError, match="is too large"):
            _check_count(5_000_001, "test")


class TestAsI32:
    """Tests for _as_i32 function."""

    def test_positive(self) -> None:
        """Test positive value."""
        assert _as_i32(0x12345678) == 0x12345678

    def test_negative(self) -> None:
        """Test negative value (two's complement)."""
        # 0xFFFFFFFF is -1 in 32-bit two's complement
        assert _as_i32(0xFFFFFFFF) == -1
        # 0x80000000 is -2147483648
        assert _as_i32(0x80000000) == -2147483648

    def test_zero(self) -> None:
        """Test zero."""
        assert _as_i32(0) == 0


class TestParseCatalog:
    """Tests for parse_catalog function."""

    def test_empty_catalog(self) -> None:
        """Test parsing empty catalog."""
        # Magic (2 bytes) + 0 entries, 0 types, 0 groups (3 varints)
        data = struct.pack(">H", CATALOG_MAGIC_NUMBER) + b"\x00\x00\x00"
        entries = parse_catalog(data)
        assert entries == []

    def test_single_entry(self) -> None:
        """A one-entry catalog parses back to the values it was built from.

        The binary layout is produced by ``tests.helpers.catalog_builder`` (the
        same encoder the integration tests use), so this pins the parser against
        a real object instead of a hand-assembled byte string.
        """
        from prism_sync.catalog import decode_catalog
        from prism_sync.crc import root_label_crc
        from prism_sync.models import ResourceType
        from tests.helpers.catalog_builder import SpecEntry, SyntheticCatalog

        catalog = SyntheticCatalog()
        entry = SpecEntry(
            label="single", type_name="asset", resource_type=64, size=100, checksum=7
        )
        name, size = catalog.add_catalog(
            checksum=0x1234,
            label_crc=root_label_crc("9.9.9", "12345678"),
            seed=0,
            entries=[entry],
            types=["asset"],
        )
        blob = catalog.files[f"/r/{name[:2]}/{name}"]

        root = root_label_crc("9.9.9", "12345678")
        plain = decode_catalog(0, root, size, blob)
        entries = parse_catalog(plain)

        assert len(entries) == 1
        parsed = entries[0]
        assert parsed.label == "single"
        assert parsed.type_name == "asset"
        assert parsed.size == 100
        assert parsed.checksum == 7
        assert parsed.resource_type is ResourceType.RawPlain

    def test_invalid_magic(self) -> None:
        """Test parsing with invalid magic raises error."""
        data = b"\x00\x00\x00\x00\x00\x00"
        with pytest.raises(CatalogFormatError, match="invalid catalog magic"):
            parse_catalog(data)


class TestDecodeCatalog:
    """Tests for decode_catalog function."""

    def test_decrypt_and_decompress(self) -> None:
        """``decode_catalog`` reverses the encoder and validates the magic."""
        from prism_sync.catalog import decode_catalog
        from tests.helpers.catalog_builder import SpecEntry, SyntheticCatalog

        catalog = SyntheticCatalog()
        label_crc = 0xDEADBEEF
        name, size = catalog.add_catalog(
            checksum=0x5678,
            label_crc=label_crc,
            seed=0x1234,
            entries=[
                SpecEntry(
                    label="a", type_name="asset", resource_type=64, size=4, checksum=1
                )
            ],
            types=["asset"],
        )
        blob = catalog.files[f"/r/{name[:2]}/{name}"]

        plain = decode_catalog(0x1234, label_crc, size, blob)

        assert plain[:2] == (0xBC10).to_bytes(2, "big")
        assert parse_catalog(plain)[0].label == "a"

    def test_wrong_seed_is_rejected(self) -> None:
        """A mismatched key yields garbage that fails the magic check."""
        from prism_sync.catalog import decode_catalog
        from tests.helpers.catalog_builder import SpecEntry, SyntheticCatalog

        catalog = SyntheticCatalog()
        name, size = catalog.add_catalog(
            checksum=1,
            label_crc=2,
            seed=3,
            entries=[
                SpecEntry(
                    label="a", type_name="asset", resource_type=64, size=1, checksum=1
                )
            ],
            types=["asset"],
        )
        blob = catalog.files[f"/r/{name[:2]}/{name}"]

        with pytest.raises(CatalogFormatError):
            decode_catalog(999, 2, size, blob)


class TestCatalogFormatError:
    """Tests for CatalogFormatError exception."""

    def test_message(self) -> None:
        """Test exception message."""
        exc = CatalogFormatError("test error")
        assert str(exc) == "test error"
        assert isinstance(exc, ValueError)
