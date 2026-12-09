# mypy cannot follow the module-level monkeypatching the CLI tests rely on:
# they replace attributes on ``prism_sync.cli`` (and read objects back out
# of recording closures), which mypy sees as ``object``/missing attributes.
# pyright: reportGeneralTypeIssues=false, reportAttributeAccessIssue=false
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import ClassVar

import pytest

from prism_sync.cli import (
    EXIT_INTERRUPTED,
    EXIT_PARTIAL,
    EXIT_PROFILE,
    EXIT_SYNC,
    EXIT_USAGE,
    EXIT_VERSION,
    ConnectionOptions,
    Console,
    ProfileSelectionError,
    build_parser,
    build_selection,
    main,
    select_profile,
    validate_connection,
)
from prism_sync.models import (
    CatalogAsset,
    CatalogEntry,
    ResourceType,
    SyncOutcome,
    SyncResult,
    VersionCheck,
    VersionProfile,
)
from prism_sync.version import VersionError

PROFILE_OK = {"gameVersion": "9.9.9", "versionHash": "test-hash"}


def _write(tmp_path: Path, name: str, payload: object) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _outcome(
    *,
    failed: int = 0,
    downloaded: int = 0,
    skipped: int = 0,
    resumed: int = 0,
    up_to_date: bool = False,
) -> SyncOutcome:
    """Build a ``SyncOutcome`` without touching the network or the disk."""
    check = VersionCheck(
        game_version="9.9.9",
        remote_resource_version="20006500@AAAA",
        remote_simple="20006500",
        local=None,
        up_to_date=up_to_date,
        reason="up to date" if up_to_date else "no local version marker",
    )
    if up_to_date:
        return SyncOutcome(check=check, result=None, marker_written=False)
    result = SyncResult(
        downloaded=downloaded,
        skipped=skipped,
        failed=failed,
        resumed=resumed,
        catalog_count=1,
        total_asset_count=downloaded + skipped + failed,
    )
    return SyncOutcome(check=check, result=result, marker_written=failed == 0)


class _FakeClient:
    """Records construction and closing so the lifecycle can be asserted."""

    instances: ClassVar[list[_FakeClient]] = []

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = dict(kwargs)
        self.closed = False
        self.entered = False
        _FakeClient.instances.append(self)

    def __enter__(self) -> _FakeClient:
        self.entered = True
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.closed = True


def _patch_sync(
    monkeypatch: pytest.MonkeyPatch,
    outcome: SyncOutcome | BaseException,
    *,
    remote: str | BaseException = "20006500@AAAA",
    captured: dict[str, object] | None = None,
) -> dict[str, object]:
    """Wire ``cli`` to a fake version lookup, client and sync entry point."""
    _FakeClient.instances = []
    recorded: dict[str, object] = {}

    def fake_resolve(profile: VersionProfile, **kwargs: object) -> str:
        recorded["profile"] = profile
        recorded["resolve_kwargs"] = dict(kwargs)
        if isinstance(remote, BaseException):
            raise remote
        return remote

    def fake_sync(client: object, version: str, **kwargs: object) -> SyncOutcome:
        recorded["version"] = version
        recorded["output"] = kwargs.get("output")
        recorded["game_version"] = kwargs.get("game_version")
        recorded["on_progress"] = kwargs.get("on_progress")
        recorded["selection"] = kwargs.get("selection")
        recorded["force"] = kwargs.get("force")
        recorded["verify"] = kwargs.get("verify")
        recorded["deep"] = kwargs.get("deep")
        if "jobs" in kwargs:
            recorded["jobs"] = kwargs["jobs"]
        if captured is not None:
            captured.update(recorded)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr("prism_sync.cli.resolve_remote_version", fake_resolve)
    monkeypatch.setattr("prism_sync.cli.HttpClient", _FakeClient)
    monkeypatch.setattr("prism_sync.cli.sync_if_needed", fake_sync)
    return recorded


# --------------------------------------------------------------------------
# Argument parsing
# --------------------------------------------------------------------------


class TestParserShape:
    """The parser exposes exactly the documented surface."""

    def test_parser_has_sync_subcommand(self) -> None:
        """``sync`` parses its output directory."""
        parser = build_parser()
        args = parser.parse_args(["sync", "--output", "out"])
        assert args.command == "sync"
        assert args.output == "out"
        assert args.profile is None
        assert args.profile_name is None

    def test_output_is_required(self) -> None:
        """Omitting ``--output`` is a usage error."""
        parser = build_parser()
        with pytest.raises(SystemExit) as excinfo:
            parser.parse_args(["sync"])
        assert excinfo.value.code == EXIT_USAGE

    def test_profile_options_parse(self) -> None:
        """``--profile`` and ``--profile-name`` are accepted together."""
        parser = build_parser()
        args = parser.parse_args(
            ["sync", "--output", "o", "--profile", "p.json", "--profile-name", "b"]
        )
        assert args.profile == "p.json"
        assert args.profile_name == "b"

    def test_run_without_command_is_rejected(self) -> None:
        """No subcommand still parses, but ``main`` refuses to act."""
        assert build_parser().parse_args([]).command is None


class TestHelp:
    """``--help`` works at both levels."""

    def test_top_level_help(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Top-level help lists the ``sync`` command."""
        with pytest.raises(SystemExit) as excinfo:
            main(["--help"])
        assert excinfo.value.code == 0
        out = capsys.readouterr().out
        assert "prism-sync" in out
        assert "sync" in out

    def test_sync_help_shows_options(self, capsys: pytest.CaptureFixture[str]) -> None:
        """``sync --help`` documents all three options."""
        with pytest.raises(SystemExit) as excinfo:
            main(["sync", "--help"])
        assert excinfo.value.code == 0
        out = capsys.readouterr().out
        for flag in ("--output", "--profile", "--profile-name"):
            assert flag in out


# --------------------------------------------------------------------------
# Profile selection
# --------------------------------------------------------------------------


class TestSelectProfile:
    """How a document turns into a single profile."""

    def test_single_profile_document(self, tmp_path: Path) -> None:
        """A bare ``{gameVersion, versionHash}`` object is used directly."""
        path = _write(tmp_path, "single.json", PROFILE_OK)

        profile = select_profile(path, None)

        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "9.9.9"

    def test_multiple_profiles_with_default(self, tmp_path: Path) -> None:
        """An explicit ``default`` is honoured."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "default": "beta",
                "profiles": {
                    "alpha": {"gameVersion": "1", "versionHash": "ha"},
                    "beta": {"gameVersion": "2", "versionHash": "hb"},
                },
            },
        )

        profile = select_profile(path, None)

        assert profile.game_version == "2"

    def test_multiple_profiles_without_default_requires_name(
        self, tmp_path: Path
    ) -> None:
        """Several profiles and no default is an error, not a silent pick."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "profiles": {
                    "alpha": {"gameVersion": "1", "versionHash": "ha"},
                    "beta": {"gameVersion": "2", "versionHash": "hb"},
                }
            },
        )

        with pytest.raises(ProfileSelectionError, match="pass --profile-name"):
            select_profile(path, None)

    def test_explicit_name_selects_profile(self, tmp_path: Path) -> None:
        """``--profile-name`` overrides the document default."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "default": "alpha",
                "profiles": {
                    "alpha": {"gameVersion": "1", "versionHash": "ha"},
                    "beta": {"gameVersion": "2", "versionHash": "hb"},
                },
            },
        )

        profile = select_profile(path, "beta")

        assert profile.game_version == "2"

    def test_unknown_name_lists_available(self, tmp_path: Path) -> None:
        """A wrong name reports the alternatives."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "profiles": {
                    "alpha": {"gameVersion": "1", "versionHash": "ha"},
                    "beta": {"gameVersion": "2", "versionHash": "hb"},
                }
            },
        )

        with pytest.raises(ProfileSelectionError, match=r"available: alpha, beta"):
            select_profile(path, "gamma")

    def test_missing_file(self, tmp_path: Path) -> None:
        """A missing document is an error."""
        with pytest.raises(ProfileSelectionError, match="profile file not found"):
            select_profile(tmp_path / "absent.json", None)

    def test_malformed_json(self, tmp_path: Path) -> None:
        """Unparsable JSON is an error."""
        path = tmp_path / "bad.json"
        path.write_text("not json", encoding="utf-8")

        with pytest.raises(ProfileSelectionError, match="cannot parse profile file"):
            select_profile(path, None)

    def test_missing_required_field(self, tmp_path: Path) -> None:
        """A profile without a version hash is rejected."""
        path = _write(tmp_path, "partial.json", {"gameVersion": "9.9.9"})

        with pytest.raises(ProfileSelectionError):
            select_profile(path, None)

    def test_directory_instead_of_file(self, tmp_path: Path) -> None:
        """A directory path fails instead of being treated as a document."""
        target = tmp_path / "adir"
        target.mkdir()

        with pytest.raises(ProfileSelectionError):
            select_profile(target, None)


# --------------------------------------------------------------------------
# main() behaviour
# --------------------------------------------------------------------------


class TestMainBehaviour:
    """Exit codes and messaging."""

    def test_no_command_prints_help_and_returns_usage(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Bare invocation prints usage to stderr."""
        assert main([]) == EXIT_USAGE
        assert "prism-sync" in capsys.readouterr().err

    def test_sync_success_returns_0(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A clean run reports the counts and exits with 0."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(failed=0, downloaded=3, skipped=1))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == 0
        err = capsys.readouterr().err
        assert "downloaded 3" in err
        assert "skipped 1" in err
        assert "failed 0" in err

    def test_profile_error_returns_3(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Profile problems map to exit code 3."""
        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(tmp_path / "absent.json"),
            ]
        )

        assert code == EXIT_PROFILE
        assert "profile file not found" in capsys.readouterr().err

    def test_ambiguous_profiles_return_3(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Several profiles without a default is a profile error."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "profiles": {
                    "a": {"gameVersion": "1", "versionHash": "ha"},
                    "b": {"gameVersion": "2", "versionHash": "hb"},
                }
            },
        )

        code = main(["sync", "--all", "--output", "out", "--profile", str(path)])

        assert code == EXIT_PROFILE
        assert "--profile-name" in capsys.readouterr().err

    def test_invalid_subcommand_exits_usage(self) -> None:
        """An unknown subcommand is rejected by argparse."""
        with pytest.raises(SystemExit) as excinfo:
            main(["nope"])
        assert excinfo.value.code == EXIT_USAGE


# --------------------------------------------------------------------------
# Sync execution (network and disk mocked out)
# --------------------------------------------------------------------------


class TestSyncFlow:
    """The CLI wires the library calls together in the right order."""

    def test_remote_version_is_queried_with_the_selected_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``resolve_remote_version`` receives the selected profile."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(["sync", "--all", "--output", "out", "--profile", str(profile_path)])

        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "9.9.9"

    def test_sync_receives_version_game_version_and_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The three values the library needs are forwarded verbatim."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(["sync", "--all", "--output", "assets", "--profile", str(profile_path)])

        assert recorded["version"] == "20006500@AAAA"
        assert recorded["game_version"] == "9.9.9"
        assert str(recorded["output"]).endswith("assets")

    def test_client_is_created_once_and_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Exactly one client is built, entered and closed."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(["sync", "--all", "--output", "out", "--profile", str(profile_path)])

        assert len(_FakeClient.instances) == 1
        client = _FakeClient.instances[0]
        assert client.entered is True
        assert client.closed is True

    def test_client_closed_on_sync_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failing sync still closes the client."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, RuntimeError("boom"))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == EXIT_SYNC
        assert _FakeClient.instances[0].closed is True

    def test_no_client_when_version_lookup_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed version lookup never opens a client."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(), remote=VersionError("c010004"))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == EXIT_VERSION
        assert _FakeClient.instances == []


class TestSyncExitCodes:
    """Every failure mode maps to a distinct exit code."""

    def test_up_to_date_returns_0(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Nothing to do still exits 0 and says so."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(up_to_date=True))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == 0
        assert "already up to date" in capsys.readouterr().err

    def test_version_lookup_failure_returns_4(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A gRPC failure is exit code 4."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(), remote=VersionError("force update"))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == EXIT_VERSION
        err = capsys.readouterr().err
        assert "cannot resolve the remote version" in err
        assert "force update" in err

    def test_sync_exception_returns_5(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An unexpected sync error is exit code 5."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, RuntimeError("catalog exploded"))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == EXIT_SYNC
        err = capsys.readouterr().err
        assert "synchronization failed" in err
        assert "catalog exploded" in err

    def test_partial_failure_returns_6(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``failed > 0`` is exit 6 even though no exception escaped."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(failed=2, downloaded=1))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == EXIT_PARTIAL
        assert "failed 2" in capsys.readouterr().err

    def test_profile_error_still_returns_3(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Profile problems are detected before any network work starts."""
        _patch_sync(monkeypatch, _outcome())

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(tmp_path / "absent.json"),
            ]
        )

        assert code == EXIT_PROFILE
        assert _FakeClient.instances == []


# --------------------------------------------------------------------------
# Console: quiet / verbose / TTY
# --------------------------------------------------------------------------


class _FakeStream:
    """In-memory stream with a configurable ``isatty`` answer."""

    def __init__(self, *, tty: bool) -> None:
        self.tty = tty
        self.chunks: list[str] = []

    def write(self, text: str) -> int:
        self.chunks.append(text)
        return len(text)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return self.tty

    @property
    def text(self) -> str:
        return "".join(self.chunks)


def _asset(name: str = "a.asset") -> CatalogAsset:
    entry = CatalogEntry(
        label=name,
        type_name="asset",
        size=1,
        checksum=1,
        seed=0,
        label_crc=2,
        priority=0,
        resource_type=ResourceType.RawPlain,
        resource_type_value=int(ResourceType.RawPlain),
    )
    return CatalogAsset(
        entry=entry,
        catalog_label="root",
        output_path=name,
        relative_path=name,
        real_name="deadbeef",
    )


class TestConsoleTTY:
    """Progress rendering differs between a terminal and a redirected log."""

    def test_tty_progress_uses_carriage_return(self) -> None:
        """On a TTY the line is rewritten in place and finished at 100%."""
        stream = _FakeStream(tty=True)
        console = Console(stream=stream)

        console.progress(_asset(), 1, 2)
        console.progress(_asset(), 2, 2)

        text = stream.text
        assert "\r" in text
        assert "1/2" in text
        assert "2/2" in text
        assert text.endswith("\n")
        assert text.count("\n") == 1

    def test_non_tty_progress_is_coarse(self) -> None:
        """Without a TTY only milestone lines are printed, not one per asset."""
        stream = _FakeStream(tty=False)
        console = Console(stream=stream)

        for done in range(1, 101):
            console.progress(_asset(), done, 100)

        lines = [line for line in stream.text.splitlines() if line]
        assert len(lines) <= 12
        assert any("100/100" in line for line in lines)
        assert "\r" not in stream.text

    def test_quiet_suppresses_progress(self) -> None:
        """``--quiet`` emits no progress at all."""
        stream = _FakeStream(tty=True)
        console = Console(quiet=True, stream=stream)

        console.progress(_asset(), 1, 1)

        assert stream.text == ""


class TestConsoleModes:
    """Status, debug and error routing."""

    def test_status_suppressed_by_quiet(self) -> None:
        """Routine lines disappear under ``--quiet``."""
        stream = _FakeStream(tty=False)
        console = Console(quiet=True, stream=stream)

        console.status("synchronizing")

        assert stream.text == ""

    def test_error_always_shown(self) -> None:
        """Errors survive ``--quiet``."""
        stream = _FakeStream(tty=False)
        console = Console(quiet=True, stream=stream)

        console.error("boom")

        assert "boom" in stream.text

    def test_debug_requires_verbose(self) -> None:
        """Detail lines only appear with ``--verbose``."""
        quiet_stream = _FakeStream(tty=False)
        Console(stream=quiet_stream).debug("hidden")
        assert quiet_stream.text == ""

        verbose_stream = _FakeStream(tty=False)
        Console(verbose=True, stream=verbose_stream).debug("shown")
        assert "shown" in verbose_stream.text

    def test_quiet_and_verbose_are_mutually_exclusive(self) -> None:
        """argparse rejects the combination instead of picking one."""
        with pytest.raises(SystemExit) as excinfo:
            build_parser().parse_args(["sync", "--output", "o", "--quiet", "--verbose"])
        assert excinfo.value.code == EXIT_USAGE


# --------------------------------------------------------------------------
# Wiring of on_progress, quiet, verbose, interrupts
# --------------------------------------------------------------------------


class TestProgressWiring:
    """The callback handed to the library is the console's own."""

    def test_on_progress_is_forwarded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``sync_if_needed`` receives a callable progress sink."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        captured: dict[str, object] = {}
        _patch_sync(monkeypatch, _outcome(downloaded=1), captured=captured)

        main(["sync", "--all", "--output", "out", "--profile", str(profile_path)])

        hook = captured.get("on_progress")
        assert callable(hook)

    def test_progress_callback_renders(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Invoking the forwarded callback reaches the console."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        captured: dict[str, object] = {}
        _patch_sync(monkeypatch, _outcome(downloaded=1), captured=captured)

        main(["sync", "--all", "--output", "out", "--profile", str(profile_path)])

        hook = captured["on_progress"]
        assert callable(hook)
        hook(_asset("x.asset"), 1, 1)  # must not raise


class TestInterrupt:
    """Ctrl-C is reported tidily and still closes the client."""

    def test_keyboard_interrupt_returns_130(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """An interrupt maps to 130 with no traceback."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, KeyboardInterrupt())

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == EXIT_INTERRUPTED
        err = capsys.readouterr().err
        assert "interrupted" in err
        assert "Traceback" not in err

    def test_client_closed_after_interrupt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The ``with`` block still runs its exit path."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, KeyboardInterrupt())

        main(["sync", "--all", "--output", "out", "--profile", str(profile_path)])

        assert _FakeClient.instances[0].closed is True


class TestVerboseOutput:
    """``--verbose`` adds stage detail without changing results."""

    def test_verbose_prints_stages(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Game version, target and remote version are echoed."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--verbose",
            ]
        )

        assert code == 0
        err = capsys.readouterr().err
        assert "game version" in err
        assert "remote resource version" in err
        assert "gRPC target" in err

    def test_quiet_keeps_errors_only(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """``--quiet`` drops the summary but still reports failures."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(failed=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--quiet",
            ]
        )

        assert code == EXIT_PARTIAL
        err = capsys.readouterr().err
        assert "failed to download" in err
        assert "downloaded" not in err


class TestSummary:
    """The final line reports the ``SyncResult`` counters."""

    def test_summary_reports_counts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """All four counters appear."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=3, skipped=2, resumed=1, failed=0))

        main(["sync", "--all", "--output", "out", "--profile", str(profile_path)])

        err = capsys.readouterr().err
        for fragment in ("downloaded 3", "skipped 2", "failed 0", "resumed 1"):
            assert fragment in err


# --------------------------------------------------------------------------
# Filters and sync options (F-3-E)
# --------------------------------------------------------------------------


def _args(**overrides: object) -> argparse.Namespace:
    """Build a ``sync`` namespace with everything defaulted."""
    base = {
        "output": "out",
        "profile": None,
        "profile_name": None,
        "types": None,
        "max_size": None,
        "include": [],
        "exclude": [],
        "all": False,
        "jobs": None,
        "force": False,
        "verify": False,
        "quiet": False,
        "verbose": False,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


class TestBuildSelection:
    """Filter flags map onto the library's ``Selection``."""

    def test_no_filters_is_inactive(self) -> None:
        """A bare command produces an inactive selection."""
        assert build_selection(_args()).active is False

    def test_types_uses_shared_parser(self) -> None:
        """``--types`` goes through ``parse_types`` (lowercased, split)."""
        selection = build_selection(_args(types="TXT, png"))

        assert selection.types == frozenset({"txt", "png"})
        assert selection.active is True

    def test_max_size_uses_shared_parser(self) -> None:
        """``--max-size`` goes through ``parse_size``."""
        selection = build_selection(_args(max_size="64KB"))

        assert selection.max_size == 64 * 1024

    def test_include_and_exclude_are_tuples(self) -> None:
        """Repeated globs become tuples."""
        selection = build_selection(_args(include=["a/*", "b/*"], exclude=["*.tmp"]))

        assert selection.include == ("a/*", "b/*")
        assert selection.exclude == ("*.tmp",)

    def test_combined_filters(self) -> None:
        """All four filters can be combined."""
        selection = build_selection(
            _args(types="txt", max_size="1KB", include=["x/*"], exclude=["y/*"])
        )

        assert selection.types == frozenset({"txt"})
        assert selection.max_size == 1024
        assert selection.include == ("x/*",)
        assert selection.exclude == ("y/*",)

    @pytest.mark.parametrize("bad", ["abc", "1XB", "GB"])
    def test_invalid_max_size_raises(self, bad: str) -> None:
        """A malformed size is rejected."""
        with pytest.raises(ValueError):
            build_selection(_args(max_size=bad))

    def test_empty_max_size_is_treated_as_absent(self) -> None:
        """An empty ``--max-size`` means "no size limit"."""
        assert build_selection(_args(max_size="")).max_size is None

    def test_empty_types_is_treated_as_absent(self) -> None:
        """An empty ``--types`` means "no type filter", not an error."""
        selection = build_selection(_args(types=""))

        assert selection.types is None
        assert selection.active is False

    @pytest.mark.parametrize("value", ["   ", " , "])
    def test_blank_types_raises(self, value: str) -> None:
        """A whitespace-only ``--types`` reaches the parser and is rejected."""
        with pytest.raises(ValueError, match="at least one value"):
            build_selection(_args(types=value))


class TestFullSyncGuard:
    """Running without a filter must be confirmed explicitly."""

    def test_no_filter_is_refused(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The default is to refuse rather than start a 24 GB download."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(["sync", "--output", "out", "--profile", str(profile_path)])

        assert code == EXIT_USAGE
        err = capsys.readouterr().err
        assert "no filter given" in err
        assert "--all" in err
        assert _FakeClient.instances == []

    def test_all_allows_full_sync(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--all`` confirms the intention and the run proceeds."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            ["sync", "--all", "--output", "out", "--profile", str(profile_path)]
        )

        assert code == 0
        selection = recorded["selection"]
        assert selection is not None
        assert selection.active is False

    def test_filter_alone_is_enough(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Any active filter removes the guard."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--max-size",
                "1KB",
            ]
        )

        assert code == 0

    def test_all_with_filter_still_passes_selection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--all`` plus a filter forwards the filter, it is not dropped."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--types",
                "txt",
            ]
        )

        selection = recorded["selection"]
        assert selection is not None
        assert selection.types == frozenset({"txt"})


class TestOptionForwarding:
    """``--jobs``/``--force``/``--verify``/``--deep`` reach the library unchanged."""

    def test_selection_is_forwarded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The built selection is handed to ``sync_if_needed``."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--types",
                "txt",
                "--max-size",
                "2KB",
                "--include",
                "song/*",
                "--exclude",
                "*.bak",
            ]
        )

        selection = recorded["selection"]
        assert selection.types == frozenset({"txt"})
        assert selection.max_size == 2048
        assert selection.include == ("song/*",)
        assert selection.exclude == ("*.bak",)

    def test_jobs_force_verify_forwarded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """All three flags are forwarded verbatim."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--types",
                "txt",
                "--jobs",
                "3",
                "--force",
                "--verify",
                "--deep",
            ]
        )

        assert recorded["jobs"] == 3
        assert recorded["force"] is True
        assert recorded["verify"] is True
        assert recorded["deep"] is True

    def test_defaults_are_not_overridden(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without the flags the library defaults are left in place."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--types",
                "txt",
            ]
        )

        assert "jobs" not in recorded
        assert recorded["force"] is False
        assert recorded["verify"] is False
        assert recorded["deep"] is False

    @pytest.mark.parametrize("jobs", [0, -1, 17, 99])
    def test_jobs_out_of_range_is_usage_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int
    ) -> None:
        """The library bound (1..16) is enforced before any work starts."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--jobs",
                str(jobs),
            ]
        )

        assert code == EXIT_USAGE
        assert _FakeClient.instances == []

    @pytest.mark.parametrize("jobs", [1, 8, 16])
    def test_jobs_in_range_is_accepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int
    ) -> None:
        """Boundary values inside the range are allowed."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--types",
                "txt",
                "--jobs",
                str(jobs),
            ]
        )

        assert code == 0
        assert recorded["jobs"] == jobs

    def test_invalid_filter_is_usage_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A malformed ``--max-size`` exits 2 with a clear message."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--output",
                "out",
                "--profile",
                str(profile_path),
                "--max-size",
                "bogus",
            ]
        )

        assert code == EXIT_USAGE
        assert "invalid filter" in capsys.readouterr().err


# --------------------------------------------------------------------------
# Batch 1: resource version passthrough and connection options
# --------------------------------------------------------------------------

VALID_VERSION = "20006500@Y/Hfn4F3ipto1cz9Xl5Djro="


class TestResourceVersionPassthrough:
    """``--resource-version`` skips gRPC and the profile lookup."""

    def test_version_is_forwarded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The supplied version reaches ``resolve_remote_version``."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert code == 0
        assert recorded["resolve_kwargs"].get("resource_version") == VALID_VERSION

    def test_no_profile_works_without_one(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """Omitting --profile keeps a direct version usable on its own."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
                "--game-version",
                "9.9.9",
                "--verbose",
            ]
        )

        assert code == 0
        assert "profile" in recorded
        assert "skipping the profile lookup" in capsys.readouterr().err

    def test_missing_profile_is_not_ignored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """An explicitly given but absent profile is still an error."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(tmp_path / "does-not-exist.json"),
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert code == EXIT_PROFILE
        assert "profile file not found" in capsys.readouterr().err
        assert _FakeClient.instances == []

    def test_game_version_used_for_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--game-version`` fills the profile the CRC is derived from."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
                "--game-version",
                "9.9.9",
            ]
        )

        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "9.9.9"

    def test_invalid_version_is_usage_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """A malformed version is rejected with exit code 2."""
        _patch_sync(monkeypatch, _outcome(), remote=ValueError("bad version"))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                "not-a-version",
            ]
        )

        assert code == EXIT_USAGE
        assert "invalid resource version" in capsys.readouterr().err

    def test_grc_is_never_called(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The real gRPC helper must not run when a version is supplied."""
        import prism_sync.version as version_module

        called: list[object] = []
        monkeypatch.setattr(
            version_module, "fetch_resource_version", lambda *a, **k: called.append(a)
        )
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert called == []

    def test_real_resolution_skips_network(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``resolve_remote_version`` short-circuits without opening a channel."""
        import grpc

        def boom(*a: object, **k: object) -> None:
            raise AssertionError("gRPC must not be used")

        monkeypatch.setattr(grpc, "secure_channel", boom)
        from prism_sync.version import resolve_remote_version

        empty = VersionProfile(game_version="", version_hash="")
        assert resolve_remote_version(empty, resource_version=VALID_VERSION) == (
            VALID_VERSION
        )


class TestHttpOptions:
    """HTTP overrides reach ``HttpClient`` and nothing else changes."""

    def test_defaults_are_not_overridden(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No flags means no keyword arguments are passed."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert _FakeClient.instances[0].kwargs == {}

    def test_each_option_is_forwarded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every connection flag lands in the client constructor."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--connect-timeout",
                "3.5",
                "--read-timeout",
                "120",
                "--retries",
                "7",
                "--base-url",
                "https://cdn.example.test",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        kwargs = _FakeClient.instances[0].kwargs
        assert kwargs["connect_timeout"] == 3.5
        assert kwargs["read_timeout"] == 120.0
        assert kwargs["retries"] == 7
        assert kwargs["base_url"] == "https://cdn.example.test"

    def test_no_proxy_sets_trust_env_false(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--no-proxy`` maps onto ``trust_env=False``."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--no-proxy",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert _FakeClient.instances[0].kwargs["trust_env"] is False

    @pytest.mark.parametrize("value", ["0", "-1", "-0.5"])
    def test_non_positive_timeout_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        """Timeouts must be positive."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(["sync", "--all", "--output", "out", "--read-timeout", value])

        assert code == EXIT_USAGE
        assert _FakeClient.instances == []

    def test_negative_retries_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--retries`` must be non-negative."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        assert main(["sync", "--all", "--output", "out", "--retries", "-1"]) == (
            EXIT_USAGE
        )

    @pytest.mark.parametrize(
        "url", ["not-a-url", "ftp://x/y", "//host/path", "https://"]
    )
    def test_invalid_base_url_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
    ) -> None:
        """A base URL must be an absolute http(s) URL with a host."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        assert main(["sync", "--all", "--output", "out", "--base-url", url]) == (
            EXIT_USAGE
        )
        assert _FakeClient.instances == []


class TestGrpcOptions:
    """gRPC overrides are forwarded, and can be omitted."""

    def test_defaults_are_not_overridden(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without flags no gRPC keyword arguments are passed."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        path = _write(tmp_path, "p.json", PROFILE_OK)
        main(["sync", "--all", "--output", "out", "--profile", str(path)])

        kwargs = recorded["resolve_kwargs"]
        assert kwargs.get("resource_version") is None
        assert "timeout" not in kwargs
        assert "attempts" not in kwargs

    def test_timeout_and_attempts_forwarded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--grpc-timeout`` and ``--grpc-attempts`` reach the resolver."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--grpc-timeout",
                "4.5",
                "--grpc-attempts",
                "5",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        kwargs = recorded["resolve_kwargs"]
        assert kwargs["timeout"] == 4.5
        assert kwargs["attempts"] == 5

    @pytest.mark.parametrize("value", ["0", "-1"])
    def test_non_positive_grpc_timeout_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        """gRPC timeouts must be positive."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        assert main(["sync", "--all", "--output", "out", "--grpc-timeout", value]) == (
            EXIT_USAGE
        )

    @pytest.mark.parametrize("value", ["0", "-1"])
    def test_non_positive_grpc_attempts_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        """gRPC attempts must be at least one."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        assert main(["sync", "--all", "--output", "out", "--grpc-attempts", value]) == (
            EXIT_USAGE
        )


class TestConnectionOptionsHelper:
    """Direct unit tests for the small helper objects."""

    def test_client_kwargs_empty_by_default(self) -> None:
        """No overrides means no client kwargs."""
        assert ConnectionOptions().client_kwargs() == {}
        assert ConnectionOptions().version_kwargs() == {}

    def test_no_proxy_only(self) -> None:
        """``no_proxy`` maps to ``trust_env``."""
        assert ConnectionOptions(no_proxy=True).client_kwargs() == {"trust_env": False}

    @pytest.mark.parametrize(
        "opts",
        [
            ConnectionOptions(connect_timeout=0),
            ConnectionOptions(read_timeout=-1),
            ConnectionOptions(retries=-1),
            ConnectionOptions(grpc_timeout=0),
            ConnectionOptions(grpc_attempts=0),
            ConnectionOptions(base_url="nope"),
        ],
    )
    def test_validate_connection_rejects(self, opts: ConnectionOptions) -> None:
        """Bad values produce a message."""
        assert validate_connection(opts) is not None

    def test_validate_connection_accepts(self) -> None:
        """Sane values pass."""
        assert (
            validate_connection(
                ConnectionOptions(
                    base_url="https://cdn.example.test",
                    connect_timeout=1.0,
                    read_timeout=2.0,
                    retries=0,
                    grpc_timeout=1.0,
                    grpc_attempts=1,
                )
            )
            is None
        )


class TestBatch1Combinations:
    """The new flags cooperate with the existing ones."""

    def test_with_profile_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--profile-name`` still selects a profile."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "profiles": {
                    "a": {"gameVersion": "1", "versionHash": "ha"},
                    "b": {"gameVersion": "2", "versionHash": "hb"},
                }
            },
        )
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(path),
                "--profile-name",
                "b",
                "--retries",
                "2",
            ]
        )

        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "2"
        assert _FakeClient.instances[0].kwargs["retries"] == 2

    def test_with_selection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Selection filters still apply."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--output",
                "out",
                "--types",
                "txt",
                "--max-size",
                "4KB",
                "--read-timeout",
                "30",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        selection = recorded["selection"]
        assert selection is not None
        assert selection.types == frozenset({"txt"})
        assert _FakeClient.instances[0].kwargs["read_timeout"] == 30.0

    def test_with_all_and_resource_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--all`` plus a direct version keeps the whole catalog."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=3))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
                "--no-proxy",
            ]
        )

        assert code == 0
        selection = recorded["selection"]
        assert selection is not None
        assert selection.active is False
        assert _FakeClient.instances[0].kwargs == {"trust_env": False}


# --------------------------------------------------------------------------
# Batch 1 follow-up: profile handling with --resource-version
# --------------------------------------------------------------------------


class TestProfileWithResourceVersion:
    """Explicit profile flags are validated, never silently ignored."""

    def test_explicit_valid_profile_is_validated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """A good profile file is read even though gRPC is skipped."""
        path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(path),
                "--resource-version",
                VALID_VERSION,
                "--verbose",
            ]
        )

        assert code == 0
        assert "validated the supplied profile" in capsys.readouterr().err
        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "9.9.9"

    def test_unknown_profile_name_is_not_ignored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """``--profile-name`` pointing nowhere is an error."""
        path = _write(
            tmp_path,
            "multi.json",
            {
                "profiles": {
                    "a": {"gameVersion": "1", "versionHash": "ha"},
                    "b": {"gameVersion": "2", "versionHash": "hb"},
                }
            },
        )
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(path),
                "--profile-name",
                "nope",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert code == EXIT_PROFILE
        assert "unknown profile" in capsys.readouterr().err
        assert _FakeClient.instances == []

    def test_profile_name_only_without_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--profile-name`` alone still requires the default lookup."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile-name",
                "x",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        # The default lookup finds no file in a clean environment.
        assert code == EXIT_PROFILE

    def test_game_version_overrides_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--game-version`` wins over the profile's value."""
        path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(path),
                "--resource-version",
                VALID_VERSION,
                "--game-version",
                "7.7.7",
            ]
        )

        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "7.7.7"

    def test_profile_game_version_used_when_flag_absent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without ``--game-version`` the profile's value is kept."""
        path = _write(tmp_path, "p.json", PROFILE_OK)
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--profile",
                str(path),
                "--resource-version",
                VALID_VERSION,
            ]
        )

        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == "9.9.9"


class TestMissingGameVersion:
    """A missing game version produces a clear warning, not a hard error."""

    def test_warning_when_absent(self, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
        """The run continues but warns about the empty game version."""
        recorded = _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
            ]
        )

        assert code == 0
        assert "no --game-version given" in capsys.readouterr().err
        profile = recorded["profile"]
        assert isinstance(profile, VersionProfile)
        assert profile.game_version == ""

    def test_no_warning_when_present(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """Supplying ``--game-version`` silences the warning."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
                "--game-version",
                "9.9.9",
            ]
        )

        assert "no --game-version given" not in capsys.readouterr().err

    def test_quiet_suppresses_the_warning(
        self, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """``--quiet`` hides the warning but keeps the run working."""
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(
            [
                "sync",
                "--all",
                "--output",
                "out",
                "--resource-version",
                VALID_VERSION,
                "--quiet",
            ]
        )

        assert code == 0
        assert "no --game-version given" not in capsys.readouterr().err


class TestSyncErrorClassification:
    """``run_sync`` must name the failure, not flatten everything to exit 5.

    The exit code stays 5 for all of these, but the message tells the user
    whether to upgrade, fix permissions or retry.
    """

    @staticmethod
    def _run(monkeypatch: pytest.MonkeyPatch, raises: BaseException) -> str:
        import io

        import prism_sync.cli as cli

        def boom(*args: object, **kwargs: object) -> object:
            raise raises

        monkeypatch.setattr(cli, "resolve_remote_version", lambda *a, **k: "1@AAAA")
        monkeypatch.setattr(cli, "sync_if_needed", boom)
        monkeypatch.setattr(cli, "_Noop", None, raising=False)

        class _Client:
            def __init__(self, **kwargs: object) -> None: ...

            def __enter__(self) -> _Client:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

        monkeypatch.setattr(cli, "HttpClient", _Client)
        stream = io.StringIO()
        console = cli.Console(stream=stream)
        code = cli.run_sync("/tmp/out", VersionProfile("1.0", "a" * 40), console)
        return f"{code}|{stream.getvalue()}"

    def test_unsupported_resource_type_is_named(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from prism_sync.models import UnsupportedResourceType

        out = self._run(monkeypatch, UnsupportedResourceType(77))

        assert out.startswith("5|")
        assert "unsupported resource type" in out
        assert "77" in out

    def test_catalog_error_is_named(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from prism_sync.errors import CatalogTreeError

        out = self._run(monkeypatch, CatalogTreeError("duplicate label"))

        assert out.startswith("5|")
        assert "catalog is unusable" in out
        assert "duplicate label" in out

    def test_os_error_is_named(self, monkeypatch: pytest.MonkeyPatch) -> None:
        out = self._run(monkeypatch, OSError("No space left on device"))

        assert out.startswith("5|")
        assert "output directory" in out
        assert "No space left" in out

    def test_unknown_error_keeps_the_generic_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = self._run(monkeypatch, RuntimeError("weird"))

        assert out.startswith("5|")
        assert "synchronization failed" in out


class TestDryRunNeedsNoAll:
    """``--dry-run`` downloads nothing, so it must not demand ``--all``.

    Requiring it read as "confirm a full download" for a command whose whole
    point is to show what a full download would cost.
    """

    def test_dry_run_without_all_gets_past_the_guard(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """It must reach ``run_dry_run``, not stop at "no filter given".

        A stub catalog cannot be served here, so the run fails later; what
        matters is that the ``--all`` guard is no longer what stops it.
        """
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=0))

        main(["sync", "--output", "out", "--profile", str(profile_path), "--dry-run"])

        err = capsys.readouterr().err
        assert "no filter given" not in err

    def test_sync_without_all_is_still_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The guard itself must not have been loosened."""
        profile_path = _write(tmp_path, "p.json", PROFILE_OK)
        _patch_sync(monkeypatch, _outcome(downloaded=1))

        code = main(["sync", "--output", "out", "--profile", str(profile_path)])

        assert code == EXIT_USAGE
