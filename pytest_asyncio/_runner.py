"""
Run each async generator fixture in one asyncio task, from setup to teardown.

pytest calls a fixture's setup, the test and the fixture's teardown as
separate synchronous calls. A fixture's task stays alive between those
calls, so the context managers around its yield are entered and exited
in the same task.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Coroutine
from typing import Any, Generic, TypeVar

_T = TypeVar("_T")


class FixtureTask(Generic[_T]):
    """
    Run setup and teardown in one task, waiting for pytest between them.

    Between setup and teardown the fixture is held: suspended at its
    yield while pytest uses its value. A fixture cancelled while held
    (e.g., by its task group or timeout) stays held until pytest has
    torn down its dependents.
    """

    def __init__(
        self,
        gen: AsyncGenerator[_T],
        *,
        loop: asyncio.AbstractEventLoop,
        name: str,
        context: contextvars.Context,
    ) -> None:
        self.name = name
        self.cancelled_while_held: asyncio.Future[str] = loop.create_future()
        self._gen = gen
        self._yielded: asyncio.Future[_T] = loop.create_future()
        self._teardown_requested = asyncio.Event()
        self.task = loop.create_task(self._run(), context=context)

    async def set_up(self) -> _T:
        __tracebackhide__ = True
        ended_or_yielded: set[asyncio.Future[Any]] = {self.task, self._yielded}
        try:
            await asyncio.wait(ended_or_yielded, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            self.abandon()
            await self.task
            raise
        if not self._yielded.done():
            self.task.result()  # Raises the error that ended the setup.
        return self._yielded.result()

    def request_teardown(self) -> None:
        self._teardown_requested.set()

    def abandon(self) -> None:
        """End a fixture that pytest never receives."""
        # A fixture that has yielded needs its normal teardown. One already
        # asked to end may be cleaning up, which a cancellation would cut short.
        if not self._yielded.done() and not self._teardown_requested.is_set():
            self.task.cancel()
        self.request_teardown()

    async def tear_down(self) -> None:
        __tracebackhide__ = True
        self.request_teardown()
        await self.task

    async def _run(self) -> None:
        __tracebackhide__ = True
        self._yielded.set_result(await anext(self._gen))
        cancellation = await self._wait_for_teardown_request()
        try:
            if cancellation is None:
                await anext(self._gen)
            else:
                await self._gen.athrow(cancellation)
        except StopAsyncIteration:
            return
        try:
            msg = f"Async generator fixture {self.name!r} didn't stop. Yield only once."
            raise ValueError(msg)
        finally:
            # Exit the generator's context managers in this task.
            await self._gen.aclose()

    async def _wait_for_teardown_request(self) -> asyncio.CancelledError | None:
        cancellation: asyncio.CancelledError | None = None
        while not self._teardown_requested.is_set():
            try:
                await self._teardown_requested.wait()
            except asyncio.CancelledError as exc:
                # Raise the first cancellation at the yield later, as
                # asyncio.TaskGroup does, because the fixture's
                # dependents still use the fixture. Do not call
                # uncancel(): contexts that exit at the yield read the
                # cancellation count.
                if cancellation is None:
                    # Hide this wait from the traceback at the yield.
                    cancellation = exc.with_traceback(None)
                    self.cancelled_while_held.set_result(
                        f"Async fixture {self.name!r} was cancelled while in use. "
                        "Until it is torn down, async tests and fixture setups on "
                        "its event loop are cancelled."
                    )
        return cancellation


class TaskRunner:
    """
    Run async tests, and fixtures in tasks of their own, on an asyncio.Runner.

    The asyncio.Runner's main task runs the test, or waits for the
    fixture, so the asyncio.Runner handles Ctrl-C as usual.

    From when a held fixture is cancelled until it is torn down, the
    runner cancels every test and fixture setup that it runs.
    """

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
        return self._asyncio_runner.run(
            self._cancel_with_held_fixtures(coro), context=context
        )

    def start_fixture(
        self,
        gen: AsyncGenerator[_T],
        *,
        context: contextvars.Context,
        name: str,
    ) -> tuple[FixtureTask[_T], _T]:
        __tracebackhide__ = True

        for live_fixture in self._live_fixtures:
            if live_fixture.cancelled_while_held.done():
                raise asyncio.CancelledError(live_fixture.cancelled_while_held.result())
        fixture = FixtureTask(gen, loop=self.get_loop(), name=name, context=context)
        self._live_fixtures.add(fixture)
        fixture.task.add_done_callback(lambda _: self._live_fixtures.discard(fixture))
        try:
            return fixture, self.run(fixture.set_up())
        except BaseException:
            fixture.abandon()
            raise

    def finish_fixture(self, fixture: FixtureTask[_T]) -> None:
        __tracebackhide__ = True
        self._asyncio_runner.run(fixture.tear_down())

    def close(self) -> None:
        # Ctrl-C can arrive before pytest registers a fixture's teardown.
        # Such a fixture would stay held, and the loop would never close.
        for fixture in self._live_fixtures:
            fixture.request_teardown()

    async def _cancel_with_held_fixtures(self, coro: Coroutine[Any, Any, _T]) -> _T:
        """Await a test or fixture setup, cancelling it if a held fixture is."""
        __tracebackhide__ = True
        task = asyncio.current_task()
        assert task is not None

        def cancel(cancelled: asyncio.Future[str]) -> None:
            task.cancel(cancelled.result())

        cancellations = [f.cancelled_while_held for f in self._live_fixtures]
        for cancelled in cancellations:
            if cancelled.done():
                coro.close()
                raise asyncio.CancelledError(cancelled.result())
        for cancelled in cancellations:
            cancelled.add_done_callback(cancel)
        try:
            return await coro
        finally:
            for cancelled in cancellations:
                cancelled.remove_done_callback(cancel)
