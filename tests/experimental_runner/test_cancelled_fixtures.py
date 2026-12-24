"""
Async fixtures cancelled in setup, while held, or in teardown.

With asyncio_experimental_runner, async tests and fixture setups that
start on the event loop of a fixture cancelled while pytest holds it are
cancelled until pytest has torn the fixture down.
"""

from __future__ import annotations

from textwrap import dedent

from pytest import Pytester


def test_a_fixture_cancelled_during_setup_is_a_setup_error_of_its_test_only(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(loop_scope="module")
        async def resource():
            asyncio.current_task().cancel("setup cancelled")
            await asyncio.sleep(0)
            yield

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


def test_new_async_work_on_the_loop_of_a_cancelled_held_fixture_does_not_run(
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
            print("new fixture ran")
            yield

        @pytest.mark.asyncio(loop_scope="module")
        async def test_cancels_the_service(service):
            service.cancel()
            await asyncio.Event().wait()

        @pytest.mark.asyncio(loop_scope="module")
        async def test_new():
            pytest.fail("the test should not have run")

        @pytest.mark.asyncio(loop_scope="module")
        async def test_uses_new_fixture(new_fixture):
            pass
        """))

    result = pytester.runpytest_subprocess("-s", timeout=30)

    result.assert_outcomes(failed=2, errors=2)
    result.stdout.no_fnmatch_line("*new fixture ran")
    result.stdout.fnmatch_lines(
        [
            "*ERROR at setup of test_uses_new_fixture*",
            "*CancelledError: *'service' was cancelled while in use*",
            "*_ test_new _*",
            "*CancelledError: *'service' was cancelled while in use*",
        ]
    )
    assert "never awaited" not in result.stdout.str() + result.stderr.str()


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


def test_a_fixture_that_yields_as_its_parent_is_cancelled_runs_its_teardown(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def parent():
            yield asyncio.current_task()

        @pytest_asyncio.fixture
        async def resource(parent):
            asyncio.get_running_loop().call_soon(parent.cancel)
            await asyncio.sleep(0)
            yield
            print("resource closed")

        @pytest.mark.asyncio
        async def test_uses_resource(resource):
            pass
        """))

    result = pytester.runpytest_subprocess("-s", timeout=30)

    result.stdout.fnmatch_lines("*resource closed*")


def test_a_fixture_whose_setup_was_interrupted_does_not_cancel_later_tests(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        pytestmark = pytest.mark.asyncio(loop_scope="module")

        @pytest_asyncio.fixture(loop_scope="module")
        async def resource():
            async with asyncio.timeout(0.05):
                asyncio.get_running_loop().stop()
                await asyncio.sleep(0)
                yield

        async def test_uses_resource(resource):
            pass

        async def test_next():
            await asyncio.sleep(0.1)
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(passed=1, errors=1)
