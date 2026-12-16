"""Task factories that refuse fixture tasks."""

from __future__ import annotations

from textwrap import dedent

from pytest import Pytester


def test_a_refused_fixture_task_is_a_setup_error_of_every_test_using_the_fixture(
    pytester: Pytester,
):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = module")
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest_asyncio

        def reject_task(loop, coro, **kwargs):
            coro.close()
            raise RuntimeError("task creation failed")

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        def loop():
            loop = asyncio.get_event_loop()
            loop.set_task_factory(reject_task)
            yield loop
            loop.set_task_factory(None)

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        async def returned(loop):
            return 42

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        async def yielded(loop):
            yield 42

        def test_first_returned(returned):
            pass

        def test_second_returned(returned):
            pass

        def test_first_yielded(yielded):
            pass

        def test_second_yielded(yielded):
            pass
        """))

    result = pytester.runpytest_subprocess(
        "--asyncio-mode=strict", "-W", "error", timeout=30
    )

    result.assert_outcomes(errors=4)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at setup of test_first_returned*",
            "E*RuntimeError: task creation failed",
            "*ERROR at setup of test_second_returned*",
            "E*RuntimeError: task creation failed",
            "*ERROR at setup of test_first_yielded*",
            "E*RuntimeError: task creation failed",
            "*ERROR at setup of test_second_yielded*",
            "E*RuntimeError: task creation failed",
        ]
    )
