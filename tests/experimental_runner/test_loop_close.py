"""Fixtures that are still set up when their event loop closes."""

from __future__ import annotations

from textwrap import dedent

import pytest
from pytest import Pytester


def test_ctrl_c_before_pytest_registers_a_teardown_does_not_hang_the_session(
    pytester: Pytester,
):
    pytester.makepyfile(dedent("""\
        import pytest
        import pytest_asyncio

        def interrupt(finalizer):
            raise KeyboardInterrupt

        @pytest_asyncio.fixture
        async def resource(request):
            request.addfinalizer = interrupt
            yield

        @pytest.mark.asyncio
        async def test_uses_resource(resource):
            pytest.fail("the fixture setup should have been interrupted")
        """))

    result = pytester.runpytest_subprocess(timeout=30)

    assert result.ret == pytest.ExitCode.INTERRUPTED
