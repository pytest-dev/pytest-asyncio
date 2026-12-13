"""
Async fixtures cancelled in setup, while held, or in teardown.

With asyncio_experimental_runner, a fixture cancelled while
pytest holds it makes its event loop refuse new async tests and fixture
setups until pytest has torn it down.
"""

from __future__ import annotations

from textwrap import dedent

import pytest
from pytest import Pytester

_COROUTINE_CANCELLED_IN_SETUP = """\
import asyncio

import pytest_asyncio

@pytest_asyncio.fixture(loop_scope="module")
async def resource():
    asyncio.current_task().cancel("setup cancelled")
    await asyncio.sleep(0)
"""

_GENERATOR_CANCELLED_IN_SETUP = """\
import asyncio

import pytest_asyncio

@pytest_asyncio.fixture(loop_scope="module")
async def resource():
    asyncio.current_task().cancel("setup cancelled")
    await asyncio.sleep(0)
    yield
"""


@pytest.mark.parametrize(
    "conftest",
    [
        pytest.param(_COROUTINE_CANCELLED_IN_SETUP, id="coroutine"),
        pytest.param(_GENERATOR_CANCELLED_IN_SETUP, id="generator"),
    ],
)
def test_a_fixture_cancelled_during_setup_is_a_setup_error_of_its_test_only(
    pytester: Pytester, conftest: str
):
    pytester.makeconftest(conftest)
    pytester.makepyfile(dedent("""\
        import pytest

        @pytest.mark.asyncio(loop_scope="module")
        async def test_uses_resource(resource):
            pass

        @pytest.mark.asyncio(loop_scope="module")
        async def test_next():
            pass
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(errors=1, passed=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at setup of test_uses_resource*",
            "*CancelledError: setup cancelled",
            "*PytestAsyncioError: *'resource' was cancelled*",
        ]
    )


def test_new_async_work_on_the_loop_of_a_cancelled_held_fixture_is_refused(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        async def service():
            yield asyncio.current_task()

        @pytest_asyncio.fixture(loop_scope="module")
        async def new_fixture():
            pytest.fail("the loop should have refused this setup")
            yield

        @pytest.mark.asyncio(loop_scope="module")
        async def test_cancels_the_service(service):
            service.cancel()
            await asyncio.Event().wait()

        @pytest.mark.asyncio(loop_scope="module")
        async def test_refused():
            pytest.fail("the loop should have refused this test")

        @pytest.mark.asyncio(loop_scope="module")
        async def test_refused_setup(new_fixture):
            pass
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(failed=2, errors=2)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at setup of test_refused_setup*",
            "*RuntimeError: *'service' was cancelled while waiting for teardown*",
            "*_ test_refused _*",
            "*RuntimeError: *'service' was cancelled while waiting for teardown*",
        ]
    )
    assert "never awaited" not in result.stdout.str() + result.stderr.str()


def test_tests_on_other_loops_run_while_a_cancelled_fixture_is_held(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        async def service():
            yield asyncio.current_task()

        @pytest.mark.asyncio(loop_scope="module")
        async def test_cancels_the_service(service):
            service.cancel()
            await asyncio.Event().wait()

        @pytest.mark.asyncio(loop_scope="function")
        async def test_on_its_own_loop():
            pass
        """))

    result = pytester.runpytest_subprocess("-v", timeout=30)

    result.assert_outcomes(failed=1, passed=1, errors=1)
    result.stdout.fnmatch_lines(["*::test_on_its_own_loop PASSED*"])


def test_a_loop_accepts_new_tests_once_its_cancelled_fixture_is_torn_down(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(loop_scope="session")
        async def service():
            yield asyncio.current_task()

        @pytest.mark.asyncio(loop_scope="session")
        async def test_cancels_the_service(service):
            service.cancel()
            await asyncio.Event().wait()

        @pytest.mark.asyncio(loop_scope="session")
        async def test_after_teardown():
            pass
        """))

    result = pytester.runpytest_subprocess("-v", timeout=30)

    result.assert_outcomes(failed=1, passed=1, errors=1)
    result.stdout.fnmatch_lines(["*::test_after_teardown PASSED*"])


def test_a_fixture_cancelled_twice_while_held_receives_the_first_cancellation(
    pytester: Pytester,
):
    """asyncio.TaskGroup also keeps the first cancellation."""
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def parent():
            yield asyncio.current_task()

        @pytest_asyncio.fixture
        async def dependent(parent):
            yield
            parent.cancel("first")
            await asyncio.sleep(0)
            parent.cancel("second")
            await asyncio.sleep(0)

        @pytest.mark.asyncio
        async def test_uses_dependent(dependent):
            pass
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*CancelledError: first"])
