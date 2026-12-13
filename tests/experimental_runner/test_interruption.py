"""
Interruptions with asyncio_experimental_runner.

The interrupted test or fixture is cancelled, and its cleanup runs while
its fixtures are still set up. A second interruption ends
the wait for cleanup.
"""

from __future__ import annotations

import sys
from textwrap import dedent

import pytest
from pytest import Pytester


@pytest.mark.skipif(sys.platform == "win32", reason="Uses pytest-timeout's signals")
def test_pytest_timeout_lets_the_test_cleanup_use_its_fixtures(pytester: Pytester):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def report():
            with open("report.txt", "w") as stream:
                yield stream

        @pytest.mark.timeout(0.5, func_only=True)
        @pytest.mark.asyncio
        async def test_hang(report):
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                report.write("saved during cleanup")
        """))

    result = pytester.runpytest_subprocess(
        "-p",
        "timeout",
        "-o",
        "timeout_method=signal",
        timeout=30,
    )

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*_ test_hang _*", "*Failed: Timeout*0.5s*"])
    assert (pytester.path / "report.txt").read_text() == "saved during cleanup"


def test_a_test_calling_sys_exit_fails_and_later_tests_use_its_loop(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import sys

        import pytest

        @pytest.mark.asyncio(loop_scope="module")
        async def test_exits():
            sys.exit(3)

        @pytest.mark.asyncio(loop_scope="module")
        async def test_next():
            pass
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(failed=1, passed=1)
    result.stdout.fnmatch_lines(["*_ test_exits _*", "*SystemExit: 3"])
    assert "The interrupted test or fixture raised" not in result.stdout.str()


@pytest.mark.skipif(sys.platform == "win32", reason="Sends SIGINT with os.kill")
def test_ctrl_c_stops_the_session_even_if_the_test_suppresses_the_cancellation(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio
        import os
        import signal
        from pathlib import Path

        import pytest

        signal.signal(signal.SIGINT, signal.default_int_handler)

        @pytest.mark.asyncio
        async def test_interrupted():
            asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGINT)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass
            Path("finished.txt").write_text("ran to its end")

        @pytest.mark.asyncio
        async def test_next():
            pytest.fail("the session should have stopped")
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.assert_outcomes()
    assert (pytester.path / "finished.txt").read_text() == "ran to its end"


@pytest.mark.parametrize("error", ["ValueError('cleanup failed')", "SystemExit(3)"])
def test_keyboard_interrupt_stops_the_session_with_a_note_about_failed_cleanup(
    pytester: Pytester, error: str
):
    pytester.makepyfile(dedent(f"""\
        import asyncio

        import pytest

        def interrupt():
            raise KeyboardInterrupt

        @pytest.mark.asyncio
        async def test_interrupted():
            asyncio.get_running_loop().call_soon(interrupt)
            try:
                await asyncio.Event().wait()
            finally:
                raise {error}

        def test_next():
            pytest.fail("the session should have stopped")
        """))

    result = pytester.runpytest_subprocess("-W", "error", timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines([f"*The interrupted test or fixture raised {error}*"])
    assert "never retrieved" not in result.stdout.str() + result.stderr.str()


def test_a_fixture_interrupted_at_yield_is_torn_down_before_its_parent(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest
        import pytest_asyncio

        def interrupt():
            raise KeyboardInterrupt

        @pytest.fixture
        def output():
            with open("report.txt", "w") as stream:
                yield stream

        @pytest_asyncio.fixture
        async def report(output):
            asyncio.get_running_loop().call_soon(interrupt)
            yield output
            await asyncio.sleep(0)
            output.write("saved during teardown")

        @pytest.mark.asyncio
        async def test_uses_report(report):
            pytest.fail("the fixture setup should have been interrupted")
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.assert_outcomes()
    assert (pytester.path / "report.txt").read_text() == "saved during teardown"


def test_cleanup_abandoned_by_a_second_interruption_finishes_when_the_loop_closes(
    pytester: Pytester,
):
    """A stopped loop interrupts the test and its cleanup only."""
    pytester.makepyfile(dedent("""\
        import asyncio
        import gc
        from pathlib import Path

        import pytest

        @pytest.mark.asyncio(loop_scope="module")
        async def test_interrupted_twice():
            loop = asyncio.get_running_loop()
            loop.call_soon(loop.stop)
            try:
                await asyncio.Event().wait()
            finally:
                loop.call_soon(loop.stop)
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    Path("cleanup.txt").write_text("finished")

        def test_collects_garbage():
            gc.collect()
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.assert_outcomes(failed=1, passed=1)
    assert (pytester.path / "cleanup.txt").read_text() == "finished"


def test_keyboard_interrupt_during_cleanup_stops_the_session(
    pytester: Pytester,
):
    """A stopped loop is the first interruption."""
    pytester.makepyfile(dedent("""\
        import asyncio

        import pytest

        def interrupt():
            raise KeyboardInterrupt

        @pytest.mark.asyncio
        async def test_interrupted_twice():
            loop = asyncio.get_running_loop()
            loop.call_soon(loop.stop)
            try:
                await asyncio.Event().wait()
            finally:
                loop.call_soon(interrupt)
                await asyncio.Event().wait()

        def test_next():
            pytest.fail("the session should have stopped")
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.assert_outcomes()


def test_a_fixture_child_calling_sys_exit_does_not_interrupt_test_cleanup(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import asyncio
        import sys
        from pathlib import Path

        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def service():
            async with asyncio.TaskGroup() as group:
                yield group

        async def stop():
            sys.exit(3)

        @pytest.mark.asyncio
        async def test_service(service):
            service.create_task(stop())
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                Path("cleanup.txt").write_text("finished")
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    result.stdout.fnmatch_lines(["*SystemExit: 3*"])
    assert (pytester.path / "cleanup.txt").read_text() == "finished"
