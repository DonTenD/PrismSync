"""Tests for profile discovery, the config directory and atomic saves."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from prism_sync import VersionProfile, save_profiles
from prism_sync.version import (
    CONFIG_DIR_NAME,
    LEGACY_CONFIG_DIR_NAME,
    VERSION_HASH_HINT,
    resolve_profiles_path,
    user_config_dir,
)


def _profile(version: str = "9.9.9") -> dict[str, VersionProfile]:
    return {version: VersionProfile(game_version=version, version_hash="a" * 40)}


def _point_config_dir_at(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    """Point :func:`user_config_dir` at ``root`` and return what it resolved to.

    ``user_config_dir`` branches on ``os.name``/``sys.platform``, which cannot be
    faked safely (pathlib would then try to instantiate the other platform's
    Path class).  Instead every environment variable the branch reads is
    redirected -- ``APPDATA`` on Windows, ``XDG_CONFIG_HOME`` on Linux, and
    ``HOME`` for the macOS ``~/Library/Application Support`` path -- and the
    caller compares against the real return value rather than assuming which
    branch ran.
    """
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("APPDATA", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root))
    return user_config_dir()


@pytest.fixture(autouse=True)
def _no_ambient_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep ``resolve_profiles_path`` from reading the real user config."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))


class TestUserConfigDir:
    def test_uses_the_current_brand(self, tmp_path: Path) -> None:
        """The directory must match the shipped command name.

        Asserted without faking ``os.name``: pathlib builds a concrete
        ``WindowsPath``/``PosixPath`` from the real platform, so patching
        ``os.name`` makes it raise ``NotImplementedError`` on the other one.
        """
        assert user_config_dir().name == CONFIG_DIR_NAME
        assert CONFIG_DIR_NAME == "prism-sync"

    def test_legacy_name_is_still_known(self) -> None:
        """Machines from before the rename keep a readable fallback."""
        assert LEGACY_CONFIG_DIR_NAME == "prism-auto"


class TestResolveProfilesPath:
    def test_explicit_path_wins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit path is returned unchanged, existing or not."""
        target = tmp_path / "custom.json"
        monkeypatch.chdir(tmp_path)
        assert resolve_profiles_path(target) == target

    def test_cwd_document_is_preferred(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A document in the working directory beats the config directory."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "version_profiles.json").write_text("{}", encoding="utf-8")
        assert resolve_profiles_path() == tmp_path / "version_profiles.json"

    def test_falls_back_to_the_current_config_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With nothing on disk, the write location is the current brand."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("prism_sync.version.project_root", lambda: tmp_path)
        config = _point_config_dir_at(monkeypatch, tmp_path / "config")

        assert config.name == CONFIG_DIR_NAME
        resolved = resolve_profiles_path()
        assert resolved.parent == config
        assert resolved.name == "version_profiles.json"

    def test_reads_a_legacy_config_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A profile left in ``prism-auto`` is still discovered."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("prism_sync.version.project_root", lambda: tmp_path / "p")
        config = _point_config_dir_at(monkeypatch, tmp_path / "config")
        # The legacy directory is a sibling of the current one.
        legacy = config.parent / LEGACY_CONFIG_DIR_NAME
        legacy.mkdir(parents=True)
        (legacy / "version_profiles.json").write_text("{}", encoding="utf-8")

        assert resolve_profiles_path() == legacy / "version_profiles.json"


class TestSaveProfiles:
    def test_write_is_atomic_and_leaves_no_temp_files(self, tmp_path: Path) -> None:
        """Saving replaces the document without a visible half-written state."""
        target = tmp_path / "version_profiles.json"
        save_profiles(target, _profile(), "9.9.9")

        assert json.loads(target.read_text(encoding="utf-8"))["default"] == "9.9.9"
        leftovers = [p.name for p in tmp_path.iterdir() if p.name != target.name]
        assert leftovers == []

    def test_failed_write_keeps_the_previous_document(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An error while replacing must not truncate the old file."""
        target = tmp_path / "version_profiles.json"
        save_profiles(target, _profile("1.0.0"), "1.0.0")
        before = target.read_text(encoding="utf-8")

        def boom(*args: object, **kwargs: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("prism_sync._fsutil.Path.replace", boom)
        with pytest.raises(OSError, match="disk full"):
            save_profiles(target, _profile("2.0.0"), "2.0.0")

        assert target.read_text(encoding="utf-8") == before
        leftovers = [p.name for p in tmp_path.iterdir() if p.name != target.name]
        assert leftovers == []


class TestVersionHashHint:
    def test_names_a_command_that_exists(self) -> None:
        """The hint must not point at the pre-rename ``prism-auto`` CLI."""
        assert "prism-sync" in VERSION_HASH_HINT
        assert "prism-auto" not in VERSION_HASH_HINT


class TestFetchProfileBytes:
    """``fetch_profile_bytes`` pulls a profile document over HTTP.

    It is a public entry point that parses untrusted bytes, so each guard gets
    a test: size limit, SHA-256 pinning, and transport failures.
    """

    @staticmethod
    def _mock(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
        import httpx

        real_client = httpx.Client

        def patched(*args: Any, **kwargs: Any) -> httpx.Client:
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr("httpx.Client", patched)

    def test_returns_the_document(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        from prism_sync.version import fetch_profile_bytes

        payload = b'{"gameVersion":"1.0","versionHash":"abc"}'
        self._mock(monkeypatch, lambda request: httpx.Response(200, content=payload))

        assert fetch_profile_bytes("https://example.test/p.json") == payload

    def test_sha256_pin_is_enforced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import hashlib

        import httpx

        from prism_sync.version import fetch_profile_bytes

        payload = b'{"ok":true}'
        good = hashlib.sha256(payload).hexdigest()
        self._mock(monkeypatch, lambda request: httpx.Response(200, content=payload))

        assert (
            fetch_profile_bytes("https://example.test/p.json", sha256=good) == payload
        )

    def test_sha256_mismatch_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        from prism_sync.version import VersionError, fetch_profile_bytes

        self._mock(monkeypatch, lambda request: httpx.Response(200, content=b"{}"))

        with pytest.raises(VersionError, match="SHA-256 mismatch"):
            fetch_profile_bytes("https://example.test/p.json", sha256="0" * 64)

    def test_oversized_document_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import httpx

        from prism_sync.version import (
            MAX_PROFILE_BYTES,
            VersionError,
            fetch_profile_bytes,
        )

        big = b"x" * (MAX_PROFILE_BYTES + 10)
        self._mock(monkeypatch, lambda request: httpx.Response(200, content=big))

        with pytest.raises(VersionError, match="too large"):
            fetch_profile_bytes("https://example.test/p.json")

    def test_http_error_is_wrapped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        from prism_sync.version import VersionError, fetch_profile_bytes

        self._mock(monkeypatch, lambda request: httpx.Response(500))

        with pytest.raises(VersionError, match="cannot fetch profile URL"):
            fetch_profile_bytes("https://example.test/p.json")

    def test_redirect_is_followed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx

        from prism_sync.version import fetch_profile_bytes

        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            if len(seen) == 1:
                return httpx.Response(302, headers={"location": "https://cdn.test/p"})
            return httpx.Response(200, content=b"{}")

        self._mock(monkeypatch, handler)

        assert fetch_profile_bytes("https://example.test/p.json") == b"{}"
        assert len(seen) == 2


class TestImplicitProfileIsAnnounced:
    """A profile chosen by the fallback lookup must not be silent."""

    @staticmethod
    def _run(
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        explicit: bool,
        quiet: bool = False,
    ) -> str:
        import io

        import prism_sync.cli as cli

        stream = io.StringIO()
        console = cli.Console(stream=stream, quiet=quiet)
        doc = tmp_path / "version_profiles.json"
        doc.write_text('{"gameVersion":"1.0","versionHash":"a"}', encoding="utf-8")
        if explicit:
            cli.select_profile(doc, None, console=console)
        else:
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir(exist_ok=True)
            monkeypatch.chdir(elsewhere)
            monkeypatch.setattr("prism_sync.version.project_root", lambda: tmp_path)
            monkeypatch.setattr(
                "prism_sync.version.user_config_dir", lambda: tmp_path / "cfg"
            )
            cli.select_profile(None, None, console=console)
        return stream.getvalue()

    def test_fallback_path_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = self._run(monkeypatch, tmp_path, explicit=False)

        assert "using profile from" in out
        assert "version_profiles.json" in out

    def test_notice_survives_quiet(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--quiet suppresses chatter, not a warning about where the config came
        from."""
        out = self._run(monkeypatch, tmp_path, explicit=False, quiet=True)

        assert "using profile from" in out
        assert "warning:" in out

    def test_explicit_path_is_silent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = self._run(monkeypatch, tmp_path, explicit=True)

        assert "using profile from" not in out
