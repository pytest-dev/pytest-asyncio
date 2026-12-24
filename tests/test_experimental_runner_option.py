"""The asyncio_experimental_runner configuration option."""

from __future__ import annotations

from textwrap import dedent

import pytest
from pytest import MonkeyPatch, Pytester


@pytest.fixture(autouse=True)
def _ignore_runner_of_outer_session(pytester: Pytester, monkeypatch: MonkeyPatch):
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)


@pytest.mark.parametrize(
    ("setting", "same_task"),
    [
        pytest.param("", "False", id="unset"),
        pytest.param("asyncio_experimental_runner = false", "False", id="false"),
        pytest.param("asyncio_experimental_runner = true", "True", id="true"),
    ],
)
def test_only_the_enabled_option_tears_down_a_fixture_in_its_setup_task(
    pytester: Pytester, setting: str, same_task: str
):
    pytester.makeini(
        f"[pytest]\nasyncio_default_fixture_loop_scope = function\n{setting}"
    )
    pytester.makepyfile(dedent("""\
        import asyncio
        from pathlib import Path

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def resource():
            setup_task = asyncio.current_task()
            yield
            same_task = asyncio.current_task() is setup_task
            Path("same-task.txt").write_text(str(same_task))

        @pytest.mark.asyncio
        async def test_uses_resource(resource):
            pass
        """))

    result = pytester.runpytest("--asyncio-mode=strict")

    result.assert_outcomes(passed=1)
    assert (pytester.path / "same-task.txt").read_text() == same_task
