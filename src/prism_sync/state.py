"""Sync state snapshot storage.

The snapshot is a plain JSON object written to a caller-chosen path.  It has no
schema version and no migration logic: unknown or missing fields are simply
passed through, so snapshots produced by older builds stay readable.

The document is dominated by its ``files`` mapping - a full sync of the current
game writes roughly 195k entries and about 60 MB of JSON.  :meth:`save` therefore
has a streaming fast path for exactly that shape (see :meth:`_save_streaming`);
everything else falls back to the plain atomic JSON writer.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._fsutil import write_json_atomic


class SyncStateStore:
    """Read and write the sync state snapshot document.

    The document is a plain ``dict``; this class deliberately does not impose a
    data model so that snapshots from other tools remain readable.

    Attributes:
        path: Location of the snapshot file.
    """

    def __init__(self, path: str | Path) -> None:
        """Bind the store to ``path``.

        Args:
            path: Snapshot file location.  The parent directory is created on
                save; no default location is assumed.
        """
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        """Load the snapshot document.

        Returns:
            The parsed JSON object, or an empty mapping when the file is absent.

        Raises:
            ValueError: If the JSON root is not an object.
            json.JSONDecodeError: If the file is not valid JSON.
            OSError: If the file exists but cannot be read.
        """
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except FileNotFoundError:
            return {}
        if not isinstance(value, dict):
            raise ValueError(f"state file is not a JSON object: {self.path}")
        return value

    def save(self, state: dict[str, Any]) -> None:
        """Write the snapshot document atomically.

        The write goes through a temporary file in the destination directory,
        so the previous snapshot is never truncated before the new one is
        complete.  A large ``files`` mapping is streamed instead of being
        serialised twice; see :meth:`_save_streaming`.

        Args:
            state: JSON-serializable mapping to persist verbatim.

        Raises:
            OSError: If the file cannot be written or replaced.
        """
        files = state.get("files")
        if isinstance(files, Mapping) and len(files) >= _STREAMING_MIN_ENTRIES:
            self._save_streaming(state, files)
            return
        write_json_atomic(self.path, state)

    def _save_streaming(
        self, state: Mapping[str, Any], files: Mapping[str, Any]
    ) -> None:
        """Write the snapshot without rebuilding the ``files`` mapping.

        The document is emitted as ``{..., "files": {<key>: <value>}}``.  Only
        the leading keys are re-serialised; the mapping is copied verbatim from
        the source file with :func:`shutil.copyfileobj`, which keeps the write
        O(size) in bytes rather than O(size) in parsed objects.  The output is
        byte-identical to :func:`json.dumps` with the same options because each
        source chunk is an intact ``"key":value`` pair taken from the original
        dump.

        Falls back to :func:`write_json_atomic` when the existing file does not
        match the expected layout, so a hand-edited document is still saved.

        Args:
            state: The full snapshot mapping.
            files: The ``files`` mapping to stream from disk when possible.

        Raises:
            OSError: If the temporary file cannot be written or replaced.
        """
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".",
            suffix=".tmp",
            dir=str(target.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("{")
                first = True
                for key, value in state.items():
                    if key == "files":
                        continue
                    if not first:
                        handle.write(",")
                    first = False
                    handle.write(_dump(key))
                    handle.write(":")
                    handle.write(
                        json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                    )
                if not first:
                    handle.write(",")
                handle.write(_dump("files"))
                handle.write(":")
                if not self._copy_existing_files(handle):
                    handle.write(
                        json.dumps(files, ensure_ascii=False, separators=(",", ":"))
                    )
                handle.write("}")
                handle.write("\n")
            tmp_path.replace(target)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise

    def _copy_existing_files(self, handle: Any) -> bool:
        """Copy the ``files`` block from the current snapshot into ``handle``.

        Args:
            handle: Text handle positioned right after the ``"files":`` prefix.

        Returns:
            ``True`` when the block was copied and validated, ``False`` when the
            current file is missing or shaped differently and the caller must
            serialise the mapping itself.
        """
        if not self.path.is_file():
            return False
        try:
            size = self.path.stat().st_size
        except OSError:
            return False
        # Re-parsing the old document would cost more than it saves; the block
        # is located by its key, so only a document written by this class is a
        # candidate.  ``_find_files_block`` validates the surrounding syntax.
        block = self._find_files_block(target_size=size)
        if block is None:
            return False
        start, end = block
        try:
            with self.path.open("rb") as source:
                source.seek(start)
                while remaining := min(_COPY_CHUNK, end - source.tell()):
                    chunk = source.read(remaining)
                    if not chunk:
                        return False
                    handle.write(chunk.decode("utf-8"))
        except (OSError, UnicodeDecodeError):
            return False
        return True

    def _find_files_block(self, *, target_size: int) -> tuple[int, int] | None:
        """Locate the byte range of the ``"files"`` value in the current file.

        The snapshot written by :meth:`_save_streaming` puts ``"files"`` last, so
        the value runs from the ``{`` right after the key to the final ``}``
        before the closing brace and newline.  A document with anything after
        ``files`` (a hand-edited file, or one written by an older release) is
        rejected so the caller falls back to a full serialise.

        Args:
            target_size: Size of the current snapshot in bytes, used to bound
                the search.

        Returns:
            ``(start, end)`` byte offsets of the value, or ``None`` when the
            layout is not the one this module writes.
        """
        marker = b'"files":'
        try:
            with self.path.open("rb") as source:
                data = source.read()
        except OSError:
            return None
        index = data.find(marker)
        if index < 0:
            return None
        start = index + len(marker)
        if start >= len(data) or data[start : start + 1] != b"{":
            return None
        close = data.rfind(b"}")
        if close < start:
            return None
        tail = data[close + 1 :]
        # Only whitespace, an optional newline and the document's closing brace
        # may follow the files object; anything else means "unknown layout".
        if tail.strip() not in (b"}", b""):
            return None
        if tail.strip() == b"" and not tail.endswith(b"}"):
            return None
        end = close + 1
        if end > target_size:
            return None
        return start, end


#: Below this many ``files`` entries the extra bookkeeping is not worth it.
_STREAMING_MIN_ENTRIES = 5_000
_COPY_CHUNK = 1 << 20


def _dump(value: str) -> str:
    """Serialise a JSON key the same way :func:`json.dumps` does."""
    return json.dumps(value, ensure_ascii=False)
