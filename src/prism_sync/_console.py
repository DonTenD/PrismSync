"""Terminal output, progress reporting and exit codes for the CLI.

All user-facing text funnels through :class:`Console`, which keeps the quiet,
verbose, TTY and redirected-output modes consistent.  The exit codes live here
too so every command can share the same vocabulary; :mod:`prism_sync.cli`
re-exports them for backwards compatibility.
"""

from __future__ import annotations

import sys
from typing import TextIO

from .models import CatalogAsset

PROG = "prism-sync"

#: Command line was invalid.
EXIT_USAGE = 2
#: The profile document is missing, malformed or cannot be selected.
EXIT_PROFILE = 3
#: The remote version could not be resolved (gRPC / version decoding).
EXIT_VERSION = 4
#: The synchronization itself failed.
EXIT_SYNC = 5
#: The synchronization ran but some assets failed.
EXIT_PARTIAL = 6
#: ``--check`` found a newer remote version.
EXIT_UPDATE_AVAILABLE = 1
#: The selection would synchronize everything and ``--all`` was not given.
#: Alias of :data:`EXIT_USAGE`, kept because the CLI documents it by name.
EXIT_NO_SELECTION = EXIT_USAGE
#: The user interrupted the run.
EXIT_INTERRUPTED = 130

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
]


class Console:
    """Route all CLI output, honouring the quiet/verbose/TTY settings.

    Attributes:
        quiet: Suppress progress and routine status lines.
        verbose: Emit extra detail about each stage.
        is_tty: Whether the destination supports carriage-return updates.
    """

    def __init__(
        self,
        quiet: bool = False,
        verbose: bool = False,
        *,
        stream: TextIO | None = None,
        command: str = "sync",
    ) -> None:
        """Create a console bound to ``stream`` (default: stderr).

        Args:
            quiet: Suppress progress and routine status lines.
            verbose: Emit extra detail about each stage.
            stream: Destination stream; defaults to standard error.
            command: Subcommand label used as the message prefix.
        """
        self.quiet = quiet
        self.verbose = verbose
        self._stream = stream if stream is not None else sys.stderr
        self._label = f"{PROG} {command}:"
        self.is_tty = _is_tty(self._stream)
        self._last_width = 0
        self._last_milestone = 0

    # -- plain messages ---------------------------------------------------

    def status(self, message: str) -> None:
        """Print a routine line unless ``--quiet`` was requested."""
        if self.quiet:
            return
        self._end_progress_line()
        print(f"{self._label} {message}", file=self._stream)

    def debug(self, message: str) -> None:
        """Print detail only when ``--verbose`` was requested."""
        if not self.verbose:
            return
        self._end_progress_line()
        print(f"{self._label} {message}", file=self._stream)

    def warning(self, message: str) -> None:
        """Print a warning; suppressed only under ``--quiet``."""
        if self.quiet:
            return
        self._end_progress_line()
        print(f"{self._label} warning: {message}", file=self._stream)

    def notice(self, message: str) -> None:
        """Print a warning that ``--quiet`` must not hide.

        Some warnings describe how the run was configured -- e.g. that a
        profile the caller never named was chosen for them.  Suppressing those
        under ``--quiet`` would leave the user with a mystery configuration, so
        they behave like ``error`` (always shown) while still reading as a
        warning in the prefix.
        """
        self._end_progress_line()
        print(f"{self._label} warning: {message}", file=self._stream)

    def error(self, message: str) -> None:
        """Print an error; errors are never suppressed."""
        self._end_progress_line()
        print(f"{self._label} {message}", file=self._stream)

    def result(self, message: str) -> None:
        """Print the final outcome; suppressed only under ``--quiet``."""
        if self.quiet:
            self._end_progress_line()
            return
        self._end_progress_line()
        print(f"{self._label} {message}", file=self._stream)

    # -- progress ---------------------------------------------------------

    def progress(self, asset: CatalogAsset, done: int, total: int) -> None:
        """Report one finished asset.

        On a TTY the line is overwritten in place; otherwise it is emitted in
        coarse milestones so a redirected log does not grow one line per asset.
        """
        if self.quiet or total <= 0:
            return

        if self.is_tty:
            text = f"{done}/{total} {asset.relative_path}"
            if len(text) > 78:
                text = text[:75] + "..."
            padding = " " * max(0, self._last_width - len(text))
            self._stream.write(f"\r{text}{padding}")
            self._stream.flush()
            self._last_width = len(text)
            if done >= total:
                self._end_progress_line()
            return

        milestone = done * 100 // total
        if done >= total or milestone - self._last_milestone >= 10:
            self._last_milestone = milestone
            print(
                f"{self._label} {done}/{total} ({milestone}%)",
                file=self._stream,
            )

    def _end_progress_line(self) -> None:
        """Finish an in-place progress line so later messages start clean."""
        if self.is_tty and self._last_width:
            self._stream.write("\n")
            self._stream.flush()
            self._last_width = 0


def _is_tty(stream: TextIO) -> bool:
    """Return whether ``stream`` looks like an interactive terminal."""
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False
