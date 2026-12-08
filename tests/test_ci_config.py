"""Structural checks on the project's own configuration.

**What these tests are for** — they pin the *text* of the CI workflow, not its
runtime behaviour. Each assertion corresponds to a defect that already shipped
once and would otherwise regress silently:

* ``.python-version`` pinning an interpreter makes ``uv sync`` ignore the CI
  matrix, so every leg would run the same version and still look green.
* ``uv sync --frozen`` exits 0 when the lockfile is stale, so a lock check has
  to be a separate step.

The value is that deleting ``--python`` or ``uv lock --check`` fails
immediately, in the test suite, instead of silently weakening CI.

**What they are not** — they do not prove a job runs, that a step's shell
works, or that the matrix values are reachable on the runner.  They also cannot
tell the difference between a regression and a deliberate restructure: moving
to ``matrix.include``, wrapping the steps in a composite action, or replacing
``uv sync`` with ``uv run`` will trip these assertions even when the workflow
is still correct.

**When you restructure ``ci.yml``, update these assertions in the same commit.**
If an assertion no longer describes the workflow, fix the test rather than
deleting it without a replacement — the invariant it protects (the matrix is
real; the lock is checked) is what matters.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _pyproject() -> dict[str, object]:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)


@pytest.fixture(scope="module")
def ci() -> str:
    """Return the workflow text, skipping the whole module when absent."""
    if not CI.is_file():
        pytest.skip("no CI workflow in this checkout", allow_module_level=True)
    return _read(CI)


class TestCiMatrix:
    """The version matrix must actually exercise every declared version."""

    def test_sync_passes_the_matrix_python(self, ci: str) -> None:
        """Without ``--python``, ``.python-version`` wins and the axis is fake."""
        # Match the command, not the explanatory comments around it.
        sync_lines = [
            line
            for line in ci.splitlines()
            if re.match(r"^\s*(-\s*)?(run:\s*)?uv\s+sync\b", line)
        ]
        assert sync_lines, "the workflow never runs uv sync"
        for line in sync_lines:
            assert "--python" in line, (
                "uv sync must pass --python explicitly, otherwise "
                f".python-version overrides the matrix: {line.strip()}"
            )

    def test_sync_uses_the_matrix_variable(self, ci: str) -> None:
        """The quality job must wire the matrix value, not a literal."""
        assert "uv sync --frozen --python ${{ matrix.python }}" in ci

    def test_interpreter_is_verified(self, ci: str) -> None:
        """A matrix leg should fail loudly if it got the wrong interpreter."""
        assert "sys.version_info" in ci, (
            "add a step asserting the running interpreter matches "
            "matrix.python, so a silent downgrade cannot pass"
        )

    def test_lockfile_is_checked(self, ci: str) -> None:
        """``uv sync --frozen`` returns 0 for a stale lock, so check it."""
        assert "uv lock --check" in ci, (
            "uv sync --frozen does not fail on a stale lockfile; add `uv lock --check`"
        )

    def test_every_declared_python_is_in_the_matrix(self, ci: str) -> None:
        """Classifiers promise support; the matrix has to back that up."""
        declared = {
            value.split("::")[-1].strip()
            for value in _pyproject()["project"]["classifiers"]  # type: ignore[index]
            if "Programming Language :: Python :: 3." in value
        }
        match = re.search(r"python:\s*\[([^\]]+)\]", ci)
        assert match is not None, "the matrix has no python axis"
        tested = {item.strip().strip('"') for item in match.group(1).split(",")}
        missing = declared - tested
        assert not missing, (
            f"classifiers claim {sorted(missing)} but CI never runs them"
        )

    def test_requires_python_matches_the_lowest_tested(self, ci: str) -> None:
        """The floor in ``requires-python`` must be the matrix minimum."""
        requires = _pyproject()["project"]["requires-python"]  # type: ignore[index]
        floor = re.search(r">=\s*(3\.\d+)", str(requires))
        assert floor is not None
        match = re.search(r"python:\s*\[([^\]]+)\]", ci)
        assert match is not None
        tested = {item.strip().strip('"') for item in match.group(1).split(",")}
        assert floor.group(1) in tested


class TestPythonVersionPin:
    """.python-version is a developer convenience, not a CI constraint."""

    def test_pin_matches_requires_python_floor(self) -> None:
        """The pin should be a version the project claims to support."""
        pin = _read(ROOT / ".python-version").strip()
        requires = str(_pyproject()["project"]["requires-python"])  # type: ignore[index]
        floor = re.search(r">=\s*(3\.\d+)", requires)
        assert floor is not None
        assert pin >= floor.group(1), (
            f".python-version {pin} is below requires-python {requires}"
        )

    def test_ci_does_not_depend_on_the_pin(self, ci: str) -> None:
        """Documented coupling: CI passes --python precisely because of the pin."""
        assert "--python" in ci


class TestWorkflowShape:
    """Guards against a workflow that parses but never runs the gates."""

    @pytest.mark.parametrize(
        "command",
        [
            "ruff check src tests",
            "ruff format --check src tests",
            "mypy",
            "pytest",
            "--cov-fail-under=85",
        ],
    )
    def test_gate_is_wired(self, ci: str, command: str) -> None:
        assert command in ci, f"CI never runs `{command}`"

    def test_no_network_guard_exists(self, ci: str) -> None:
        """The socket guard must be a real job, not just a local addopt."""
        assert "no-network-guard" in ci
        assert "--disable-socket" in ci

    def test_tabs_are_rejected(self, ci: str) -> None:
        """YAML forbids tabs for indentation."""
        assert "\t" not in ci
