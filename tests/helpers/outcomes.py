"""Builders for the domain objects the CLI tests hand to ``sync_if_needed``.

The tests replace the real synchronizer with a stub, so the stub has to return
a well-formed :class:`~prism_sync.models.SyncOutcome`.  Centralising that
construction keeps the signature in one place and avoids drifting copies in
individual test modules.
"""

from __future__ import annotations

from prism_sync.models import SyncOutcome, VersionCheck

#: A structurally valid ``<simple>@<base64>`` resource version.
DEFAULT_REMOTE_VERSION = "20006500@Y/Hfn4F3ipto1cz9Xl5Djro="


def version_check(
    *,
    game_version: str = "2.20.0",
    remote_resource_version: str = DEFAULT_REMOTE_VERSION,
    up_to_date: bool = True,
    reason: str = "up to date",
) -> VersionCheck:
    """Return a minimal :class:`~prism_sync.models.VersionCheck`.

    Args:
        game_version: Game version being compared.
        remote_resource_version: Full ``simple@base64`` remote version.
        up_to_date: Whether the comparison says the copy is current.
        reason: Human-readable explanation of the verdict.

    Returns:
        The populated check with no local marker.
    """
    return VersionCheck(
        game_version=game_version,
        remote_resource_version=remote_resource_version,
        remote_simple=remote_resource_version.split("@", 1)[0],
        local=None,
        up_to_date=up_to_date,
        reason=reason,
    )


def up_to_date_outcome(
    *,
    game_version: str = "2.20.0",
    remote_resource_version: str = DEFAULT_REMOTE_VERSION,
) -> SyncOutcome:
    """Return the outcome of a sync that had nothing to do.

    Args:
        game_version: Game version being compared.
        remote_resource_version: Full ``simple@base64`` remote version.

    Returns:
        A ``SyncOutcome`` with ``result=None`` and no marker written.
    """
    return SyncOutcome(
        check=version_check(
            game_version=game_version,
            remote_resource_version=remote_resource_version,
        ),
        result=None,
        marker_written=False,
    )
