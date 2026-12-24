"""Run each fixture in one task, so task groups and timeouts can span its yield."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Coroutine
from contextlib import AbstractAsyncContextManager
from typing import Any, Generic, TypeVar

_T = TypeVar("_T")


class FixtureTask(Generic[_T]):
    """A task that keeps a fixture set up until pytest tears it down."""

    def __init__(
        self,
        fixture: AbstractAsyncContextManager[_T],
        *,
        name: str,
        loop: asyncio.AbstractEventLoop,
        context: contextvars.Context,
    ) -> None:
        self._name = name
        self._value: asyncio.Future[_T] = loop.create_future()
        self._teardown_requested = asyncio.Event()
        self.cancelled_while_in_use: asyncio.Future[str] = loop.create_future()
        self.task = loop.create_task(self._run(fixture), context=context)

    async def set_up(self) -> _T:
        __tracebackhide__ = True
        value_or_failure: set[asyncio.Future[Any]] = {self._value, self.task}
        try:
            await asyncio.wait(value_or_failure, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            self.abandon()
            await self.task
            raise
        setup_failed = not self._value.done()
        if setup_failed:
            self.task.result()
        return self._value.result()

    async def tear_down(self) -> None:
        __tracebackhide__ = True
        self._teardown_requested.set()
        await self.task

    def abandon(self) -> None:
        """End a fixture that pytest will not tear down."""
        if self._teardown_requested.is_set():
            return
        self._teardown_requested.set()
        still_setting_up = not self._value.done()
        if still_setting_up:
            self.task.cancel()

    async def _run(self, fixture: AbstractAsyncContextManager[_T]) -> None:
        __tracebackhide__ = True
        async with fixture as value:
            self._value.set_result(value)
            await self._wait_for_teardown_deferring_cancellation()

    async def _wait_for_teardown_deferring_cancellation(self) -> None:
        __tracebackhide__ = True
        first_cancellation: asyncio.CancelledError | None = None
        while not self._teardown_requested.is_set():
            try:
                await self._teardown_requested.wait()
            except asyncio.CancelledError as exc:
                if first_cancellation is None:
                    first_cancellation = exc
                    self.cancelled_while_in_use.set_result(
                        f"Async fixture {self._name!r} was cancelled while in use. "
                        "Until it is torn down, async tests and fixture setups on "
                        "its event loop are cancelled."
                    )
        if first_cancellation is not None:
            raise first_cancellation.with_traceback(None)


class TaskRunner:
    """Cancel async tests and fixture setups while a cancelled fixture is in use."""

    def __init__(self, asyncio_runner: asyncio.Runner) -> None:
        self._asyncio_runner = asyncio_runner
        self._live_fixtures: set[FixtureTask[Any]] = set()

    def get_loop(self) -> asyncio.AbstractEventLoop:
        return self._asyncio_runner.get_loop()

    def run(
        self,
        coro: Coroutine[Any, Any, _T],
        *,
        context: contextvars.Context | None = None,
    ) -> _T:
        __tracebackhide__ = True
        for fixture_task in self._live_fixtures:
            if fixture_task.cancelled_while_in_use.done():
                coro.close()
                raise asyncio.CancelledError(
                    fixture_task.cancelled_while_in_use.result()
                )
        return self._asyncio_runner.run(
            self._cancel_with_live_fixtures(coro), context=context
        )

    def start_fixture(
        self,
        fixture: AbstractAsyncContextManager[_T],
        *,
        name: str,
        context: contextvars.Context,
    ) -> tuple[FixtureTask[_T], _T]:
        __tracebackhide__ = True
        fixture_task = FixtureTask(
            fixture, name=name, loop=self.get_loop(), context=context
        )
        self._live_fixtures.add(fixture_task)
        fixture_task.task.add_done_callback(
            lambda _: self._live_fixtures.discard(fixture_task)
        )
        try:
            return fixture_task, self.run(fixture_task.set_up())
        except BaseException:
            fixture_task.abandon()
            raise

    def finish_fixture(self, fixture_task: FixtureTask[Any]) -> None:
        __tracebackhide__ = True
        self._asyncio_runner.run(fixture_task.tear_down())

    def abandon_live_fixtures(self) -> None:
        for fixture_task in self._live_fixtures:
            fixture_task.abandon()

    async def _cancel_with_live_fixtures(self, coro: Coroutine[Any, Any, _T]) -> _T:
        __tracebackhide__ = True
        current_task = asyncio.current_task()
        assert current_task is not None
        cancelled_by: list[asyncio.Future[str]] = []

        def cancel_current_task(cancellation: asyncio.Future[str]) -> None:
            current_task.cancel(cancellation.result())
            cancelled_by.append(cancellation)

        cancellations = [
            fixture_task.cancelled_while_in_use for fixture_task in self._live_fixtures
        ]
        for cancellation in cancellations:
            cancellation.add_done_callback(cancel_current_task)
        try:
            return await coro
        finally:
            for cancellation in cancellations:
                cancellation.remove_done_callback(cancel_current_task)
            for _ in cancelled_by:
                current_task.uncancel()
