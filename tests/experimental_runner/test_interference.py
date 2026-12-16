"""
Code that stops the event loop or cancels tasks that it did not create.

With asyncio_experimental_runner, pytest-asyncio runs the loop
until its own tasks finish. Code that interferes with them fails the
test or fixture that runs it.
"""

from __future__ import annotations

from textwrap import dedent

from pytest import Pytester


def test_a_test_cancelling_every_other_task_fails_with_a_hint_and_later_tests_run(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest

        @pytest.mark.asyncio
        async def test_cancels_every_other_task():
            others = [
                task
                for task in asyncio.all_tasks()
                if task is not asyncio.current_task()
            ]
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)

        @pytest.mark.asyncio
        async def test_next():
            pass
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(failed=1, passed=1)
    result.stdout.fnmatch_lines(
        [
            "*_ test_cancels_every_other_task _*",
            "*Cancel only tasks that your code created*",
        ]
    )


def test_a_test_that_stops_the_loop_is_cancelled_before_its_fixtures_are_torn_down(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def report():
            with open("report.txt", "w") as stream:
                yield stream

        @pytest.mark.asyncio
        async def test_stops_the_loop(report):
            asyncio.get_running_loop().stop()
            await asyncio.sleep(0)
            report.write("ran after the loop stopped")
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(failed=1)
    assert (pytester.path / "report.txt").read_text() == ""


def test_a_teardown_that_stops_the_loop_is_cancelled_before_its_parent_is_torn_down(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def output():
            with open("report.txt", "w") as stream:
                yield stream

        @pytest_asyncio.fixture
        async def report(output):
            yield
            asyncio.get_running_loop().stop()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                output.write("saved during cleanup")

        @pytest.mark.asyncio
        async def test_uses_report(report):
            pass
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(passed=1, errors=1)
    assert (pytester.path / "report.txt").read_text() == "saved during cleanup"
