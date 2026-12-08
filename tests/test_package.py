"""Verify the public package surface."""

import prism_sync


def test_version_is_exposed() -> None:
    """The package exposes a non-empty version string."""
    assert prism_sync.__version__


def test_cli_entry_point_is_callable() -> None:
    """The CLI entry point lives in ``prism_sync.cli``, not the package root."""
    from prism_sync.cli import main

    assert callable(main)
    assert not hasattr(prism_sync, "main")


def test_py_typed_marker_is_shipped() -> None:
    """``Typing :: Typed`` is only honest if the marker ships with the package."""
    import importlib.resources

    marker = importlib.resources.files("prism_sync").joinpath("py.typed")
    assert marker.is_file()


def test_version_matches_pyproject() -> None:
    """The two version declarations must not drift."""
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    with (root / "pyproject.toml").open("rb") as handle:
        declared = tomllib.load(handle)["project"]["version"]

    assert prism_sync.__version__ == declared


def test_console_module_is_reexported() -> None:
    """``prism_sync.cli`` must keep exposing Console and the exit codes."""
    import prism_sync._console as console
    import prism_sync.cli as cli

    assert cli.Console is console.Console
    for name in ("EXIT_USAGE", "EXIT_PROFILE", "EXIT_VERSION", "EXIT_SYNC"):
        assert getattr(cli, name) == getattr(console, name)
