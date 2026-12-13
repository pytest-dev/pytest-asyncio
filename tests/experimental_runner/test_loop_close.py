"""Fixtures that are still set up when their event loop closes."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncGenerator

import pytest

from pytest_asyncio._runner import TaskRunner


@pytest.mark.timeout(30)
def test_a_fixture_that_pytest_never_tears_down_is_cleaned_up_when_its_loop_closes():
    """
    Ctrl-C can arrive after a fixture's setup has finished and before its
    finalizer is registered. Pytest then never tears the fixture down.
    """
    events = []

    async def fixture() -> AsyncGenerator[None]:
        try:
            yield
        finally:
            events.append("cleaned up")

    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as asyncio_runner:
        task_runner = TaskRunner(asyncio_runner)
        task_runner.start_fixture(
            fixture(),
            context=contextvars.copy_context(),
            name="fixture",
        )
        task_runner.prepare_loop_close()

    assert events == ["cleaned up"]
