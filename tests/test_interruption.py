"""Ctrl-C while async tests and fixtures run."""

from __future__ import annotations

import sys
from textwrap import dedent

import pytest
from pytest import Pytester


@pytest.fixture(autouse=True)
def _install_default_sigint_handler(pytester: Pytester):
    pytester.makeconftest(
        "import signal; signal.signal(signal.SIGINT, signal.default_int_handler)"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Sends SIGINT with os.kill")
def test_ctrl_c_lets_the_test_cleanup_use_its_fixtures(pytester: Pytester):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(dedent("""\
        import asyncio
        import os
        import signal

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def report():
            with open("report.txt", "w") as stream:
                yield stream

        @pytest.mark.asyncio
        async def test_interrupted(report):
            asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGINT)
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                report.write("saved during cleanup")
        """))

    result = pytester.runpytest_subprocess("--asyncio-mode=strict", timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
    assert (pytester.path / "report.txt").read_text() == "saved during cleanup"


@pytest.mark.skipif(sys.platform == "win32", reason="Sends SIGINT with os.kill")
def test_ctrl_c_during_an_async_fixture_teardown_cancels_it_where_it_waits(
    pytester: Pytester,
):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(dedent("""\
        import asyncio
        import os
        import signal
        from pathlib import Path

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def resource():
            yield
            asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGINT)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                Path("teardown.txt").write_text("cancelled while waiting")
                raise

        @pytest.mark.asyncio
        async def test_uses_resource(resource):
            pass
        """))

    result = pytester.runpytest_subprocess(
        "--asyncio-mode=strict", "-W", "error", timeout=30
    )

    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.assert_outcomes(passed=1)
    assert (pytester.path / "teardown.txt").read_text() == "cancelled while waiting"
    assert "Task was destroyed" not in result.stdout.str() + result.stderr.str()


@pytest.mark.skipif(sys.platform == "win32", reason="Sends SIGINT with os.kill")
def test_ctrl_c_during_an_async_fixture_setup_lets_its_cleanup_use_its_parent(
    pytester: Pytester,
):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(dedent("""\
        import asyncio
        import os
        import signal

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def report():
            with open("report.txt", "w") as stream:
                yield stream

        @pytest_asyncio.fixture
        async def resource(report):
            asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGINT)
            try:
                await asyncio.Event().wait()
                yield
            finally:
                await asyncio.sleep(0.5)
                report.write("saved during cleanup")

        @pytest.mark.asyncio
        async def test_uses_resource(resource):
            pytest.fail("the fixture setup should have been interrupted")
        """))

    result = pytester.runpytest_subprocess("--asyncio-mode=strict", timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
    assert (pytester.path / "report.txt").read_text() == "saved during cleanup"


@pytest.mark.skipif(sys.platform == "win32", reason="Sends SIGINT with os.kill")
def test_ctrl_c_while_a_cancelled_fixture_cancels_the_test_stops_the_session(
    pytester: Pytester,
):
    pytester.makeini("""
        [pytest]
        asyncio_experimental_runner = true
        asyncio_default_fixture_loop_scope = function
    """)
    pytester.makepyfile(dedent("""\
        import asyncio
        import os
        import signal

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def service():
            yield asyncio.current_task()

        @pytest.mark.asyncio
        async def test_interrupted(service):
            service.cancel()
            try:
                await asyncio.Event().wait()
            finally:
                os.kill(os.getpid(), signal.SIGINT)
                await asyncio.Event().wait()
        """))

    result = pytester.runpytest_subprocess("--asyncio-mode=strict", timeout=30)

    result.stdout.fnmatch_lines(["*! KeyboardInterrupt !*"])
