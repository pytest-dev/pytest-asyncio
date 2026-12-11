from __future__ import annotations

import sys
from textwrap import dedent

import pytest
from pytest import Pytester


def test_task_is_cancelled_when_abandoned_by_test(pytester: Pytester):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_create_task():
            async def coroutine():
                try:
                    while True:
                        await asyncio.sleep(0)
                finally:
                    raise RuntimeError("The task should be cancelled at this point.")

            asyncio.create_task(coroutine())
        """))
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=1)


def test_pending_task_warning_disabled_by_default(pytester: Pytester):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_leaks_task():
            asyncio.create_task(asyncio.sleep(3600))
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=0)


def test_pending_task_warning_enabled_via_cli_option(pytester: Pytester):
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_leaks_task():
            asyncio.create_task(asyncio.sleep(3600), name="leaked-cli-task")
        """))
    result = pytester.runpytest(
        "--asyncio-mode=strict",
        "--asyncio-warn-on-pending-tasks",
        "-W",
        "default",
    )
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning: 1 asyncio task remained pending after test "
            "'*test_leaks_task' finished:*",
            "*leaked-cli-task*",
        ]
    )


@pytest.mark.parametrize("config_value", ("true", "1"))
def test_pending_task_warning_enabled_via_config_option(
    pytester: Pytester,
    config_value: str,
):
    pytester.makeini(dedent(f"""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = {config_value}
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_leaks_task():
            asyncio.create_task(asyncio.sleep(3600), name="leaked-ini-task")
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*leaked-ini-task*"])


@pytest.mark.parametrize("config_value", ("false", "0"))
def test_pending_task_warning_disabled_via_config_option(
    pytester: Pytester,
    config_value: str,
):
    pytester.makeini(dedent(f"""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = {config_value}
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_leaks_task():
            asyncio.create_task(asyncio.sleep(3600))
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=0)


def test_pending_task_warning_cli_overrides_config(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = false
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_leaks_task():
            asyncio.create_task(asyncio.sleep(3600), name="cli-override-task")
        """))
    result = pytester.runpytest(
        "--asyncio-mode=strict",
        "--asyncio-warn-on-pending-tasks",
        "-W",
        "default",
    )
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*cli-override-task*"])


def test_completed_and_cancelled_tasks_do_not_warn(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import contextlib
        import pytest

        @pytest.mark.asyncio
        async def test_clean_tasks():
            done_task = asyncio.create_task(asyncio.sleep(0))
            await done_task

            cancelled_task = asyncio.create_task(asyncio.sleep(3600))
            cancelled_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancelled_task
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=0)


def test_cancelled_but_not_awaited_task_warns(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_unawaited_cancel():
            async def slow_cleanup():
                try:
                    await asyncio.sleep(3600)
                finally:
                    await asyncio.sleep(3600)

            task = asyncio.create_task(slow_cleanup(), name="unawaited-cancel")
            await asyncio.sleep(0)
            task.cancel()
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*unawaited-cancel*"])


def test_multiple_pending_tasks_plural_warning(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_leaks_two_tasks():
            asyncio.create_task(asyncio.sleep(3600), name="leak-one")
            asyncio.create_task(asyncio.sleep(3600), name="leak-two")
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning: 2 asyncio tasks remained pending after test "
            "'*test_leaks_two_tasks' finished:*",
            "*leak-one*",
            "*leak-two*",
        ]
    )


@pytest.mark.parametrize(
    "warning_filter",
    (
        "error::pytest_asyncio.PendingTaskWarning",
        "error::RuntimeWarning",
    ),
)
def test_pending_task_warning_promoted_to_error_still_cancels_tasks(
    pytester: Pytester,
    warning_filter: str,
):
    pytester.makeini(dedent(f"""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            {warning_filter}
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        cancelled = False

        @pytest.mark.asyncio
        async def test_leaks_task():
            async def bg():
                global cancelled
                try:
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    cancelled = True
                    raise

            asyncio.create_task(bg(), name="promoted-error-task")

        def test_verify_leaked_task_was_cancelled():
            assert cancelled is True
        """))
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_leaks_task*",
            "*PendingTaskWarning: 1 asyncio task remained pending after test "
            "'*test_leaks_task' finished:*",
            "*promoted-error-task*",
        ]
    )


@pytest.mark.parametrize("loop_scope", ("class", "module", "package", "session"))
def test_leaking_test_does_not_blame_later_test_in_shared_loop(
    pytester: Pytester,
    loop_scope: str,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            error::pytest_asyncio.PendingTaskWarning
        """))
    pytester.makepyfile(
        __init__="",
        test_shared=dedent(f"""\
            import asyncio
            import pytest

            @pytest.mark.asyncio(loop_scope="{loop_scope}")
            class TestSharedScope:
                async def test_leaker(self):
                    asyncio.create_task(asyncio.sleep(3600), name="shared-leak")

                async def test_innocent(self):
                    await asyncio.sleep(0)
            """),
    )
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of TestSharedScope.test_leaker*",
            "*PendingTaskWarning: 1 asyncio task remained pending after test "
            "'*test_leaker' finished:*",
            "*shared-leak*",
        ]
    )
    assert (
        "ERROR at teardown of TestSharedScope.test_innocent" not in result.stdout.str()
    )


@pytest.mark.parametrize("loop_scope", ("class", "module", "session"))
def test_wider_fixture_background_task_produces_no_false_positive(
    pytester: Pytester,
    loop_scope: str,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            error::pytest_asyncio.PendingTaskWarning
        """))
    pytester.makepyfile(dedent(f"""\
        import asyncio
        import contextlib
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="{loop_scope}", loop_scope="{loop_scope}")
        async def background_service():
            child_started = asyncio.Event()
            children = []

            async def worker():
                async def child():
                    await asyncio.sleep(3600)

                await asyncio.sleep(0.01)
                children.append(asyncio.create_task(child(), name="service-child"))
                child_started.set()
                await asyncio.sleep(3600)

            task = asyncio.create_task(worker(), name="service-worker")
            yield child_started
            for t in (*children, task):
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t

        @pytest.mark.asyncio(loop_scope="{loop_scope}")
        class TestWithService:
            async def test_first(self, background_service):
                # Wait until the fixture's worker spawns a child task during test_first
                await background_service.wait()

            async def test_second(self, background_service):
                await asyncio.sleep(0)
        """))
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=2, warnings=0)


@pytest.mark.parametrize("loop_scope", ("function", "module"))
def test_function_fixture_cleans_up_task_created_by_test(
    pytester: Pytester,
    loop_scope: str,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            error::pytest_asyncio.PendingTaskWarning
        """))
    pytester.makepyfile(dedent(f"""\
        import asyncio
        import contextlib
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="function", loop_scope="{loop_scope}")
        async def task_reaper():
            tasks = []
            yield tasks
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        @pytest.mark.asyncio(loop_scope="{loop_scope}")
        async def test_hands_off_task_to_fixture(task_reaper):
            task = asyncio.create_task(asyncio.sleep(3600))
            task_reaper.append(task)
        """))
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=1, warnings=0)


def test_function_fixture_on_module_loop_blames_using_test_not_later_test(
    pytester: Pytester,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            error::pytest_asyncio.PendingTaskWarning
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="function", loop_scope="module")
        async def leaky_func_fixture():
            asyncio.create_task(asyncio.sleep(3600), name="func-fixture-leak")
            yield "ok"

        @pytest.mark.asyncio(loop_scope="module")
        async def test_uses_fixture(leaky_func_fixture):
            assert leaky_func_fixture == "ok"

        @pytest.mark.asyncio(loop_scope="module")
        async def test_unrelated():
            await asyncio.sleep(0)
        """))
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_uses_fixture*",
            "*PendingTaskWarning: 1 asyncio task remained pending after teardown of "
            "function-scoped fixture 'leaky_func_fixture':*",
            "*func-fixture-leak*",
        ]
    )
    assert "ERROR at teardown of test_unrelated" not in result.stdout.str()


def test_module_fixture_leak_identifies_fixture_and_scope(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = module
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        async def leaky_mod_fixture():
            asyncio.create_task(asyncio.sleep(3600), name="mod-fixture-leak")
            yield "ok"

        @pytest.mark.asyncio(loop_scope="module")
        async def test_uses_mod_fixture(leaky_mod_fixture):
            assert leaky_mod_fixture == "ok"

        @pytest.mark.asyncio(loop_scope="module")
        async def test_does_not_use_mod_fixture():
            await asyncio.sleep(0)
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=2, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning: 1 asyncio task remained pending after teardown of "
            "module-scoped fixture 'leaky_mod_fixture':*",
            "*mod-fixture-leak*",
        ]
    )


def test_module_fixture_on_session_loop_does_not_blame_other_module(
    pytester: Pytester,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = session
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            error::pytest_asyncio.PendingTaskWarning
        """))
    pytester.makepyfile(
        test_a=dedent("""\
            import asyncio
            import pytest
            import pytest_asyncio

            @pytest_asyncio.fixture(scope="module", loop_scope="session")
            async def leaky_mod_fixture():
                asyncio.create_task(asyncio.sleep(3600), name="mod-on-session-leak")
                yield

            @pytest.mark.asyncio(loop_scope="session")
            async def test_in_a(leaky_mod_fixture):
                await asyncio.sleep(0)
            """),
        test_b=dedent("""\
            import asyncio
            import pytest

            @pytest.mark.asyncio(loop_scope="session")
            async def test_in_b():
                await asyncio.sleep(0)
            """),
    )
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_in_a*",
            "*PendingTaskWarning: 1 asyncio task remained pending after teardown of "
            "module-scoped fixture 'leaky_mod_fixture':*",
            "*mod-on-session-leak*",
        ]
    )
    assert "ERROR at teardown of test_in_b" not in result.stdout.str()


def test_coroutine_fixture_pending_task_leak_and_clean_handoff(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import contextlib
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def handed_off_task():
            return asyncio.create_task(asyncio.sleep(3600), name="handed-off")

        @pytest_asyncio.fixture
        async def leaky_coro_fixture():
            asyncio.create_task(asyncio.sleep(3600), name="coro-fixture-leak")
            return "value"

        @pytest.mark.asyncio
        async def test_cancels_handed_off_task(handed_off_task):
            handed_off_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await handed_off_task

        @pytest.mark.asyncio
        async def test_uses_leaky_coro_fixture(leaky_coro_fixture):
            assert leaky_coro_fixture == "value"
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=2, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning: 1 asyncio task remained pending after teardown of "
            "function-scoped fixture 'leaky_coro_fixture':*",
            "*coro-fixture-leak*",
        ]
    )


def test_sync_asyncio_fixtures_pending_task_tracking(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        def leaky_sync_fixture():
            loop = asyncio.get_event_loop()
            loop.create_task(asyncio.sleep(3600), name="sync-fix-leak")
            return 1

        @pytest_asyncio.fixture
        def leaky_syncgen_fixture():
            loop = asyncio.get_event_loop()
            loop.create_task(asyncio.sleep(3600), name="syncgen-fix-leak")
            yield 2

        @pytest.mark.asyncio
        async def test_sync_fixture(leaky_sync_fixture):
            assert leaky_sync_fixture == 1

        @pytest.mark.asyncio
        async def test_syncgen_fixture(leaky_syncgen_fixture):
            assert leaky_syncgen_fixture == 2
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=2, warnings=2)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning*function-scoped fixture 'leaky_sync_fixture'*",
            "*sync-fix-leak*",
            "*PendingTaskWarning*function-scoped fixture 'leaky_syncgen_fixture'*",
            "*syncgen-fix-leak*",
        ]
    )


def test_unclosed_async_generator_with_clean_exit_does_not_warn(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import pytest

        @pytest.mark.asyncio
        async def test_unclosed_clean_agen():
            async def generator_fn():
                yield
                yield

            gen = generator_fn()
            await gen.__anext__()
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=0)


def test_unclosed_async_generator_with_hanging_finalizer_warns(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_unclosed_hanging_agen():
            async def generator_fn():
                try:
                    yield
                finally:
                    await asyncio.sleep(3600)

            gen = generator_fn()
            await gen.__anext__()
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning: 1 asyncio task remained pending after test "
            "'*test_unclosed_hanging_agen' finished:*",
        ]
    )


def test_unclosed_async_generator_spawning_task_in_finalizer_warns(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_agen_finalizer_leaks_task():
            async def generator_fn():
                try:
                    yield
                finally:
                    asyncio.create_task(asyncio.sleep(3600), name="agen-finally-leak")

            gen = generator_fn()
            await gen.__anext__()
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*agen-finally-leak*"])


def test_explicit_create_task_on_async_generator_aclose_warns(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_user_aclose_task():
            async def generator_fn():
                try:
                    yield
                finally:
                    await asyncio.sleep(3600)

            gen = generator_fn()
            await gen.__anext__()
            asyncio.create_task(gen.aclose(), name="user-aclose-task")
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*user-aclose-task*"])


def test_fire_and_forget_quick_task_alongside_unclosed_async_gen_still_warns(
    pytester: Pytester,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_quick_leak_and_clean_agen():
            async def generator_fn():
                yield
                yield

            async def quick():
                await asyncio.sleep(0)

            gen = generator_fn()
            await gen.__anext__()
            asyncio.create_task(quick(), name="quick-user-leak")
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*quick-user-leak*"])


def test_custom_task_factory_still_detects_and_attributes_pending_task(
    pytester: Pytester,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_replaces_task_factory():
            loop = asyncio.get_running_loop()

            def custom_factory(loop, coro, **kwargs):
                return asyncio.Task(coro, loop=loop, **kwargs)

            loop.set_task_factory(custom_factory)
            asyncio.create_task(asyncio.sleep(3600), name="custom-factory-leak")
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*custom-factory-leak*"])


def test_closing_event_loop_early_does_not_crash_pending_task_check(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture
        async def _event_loop():
            return asyncio.get_running_loop()

        @pytest.fixture
        def close_event_loop(_event_loop):
            yield
            _event_loop.close()

        @pytest.mark.asyncio
        async def test_closes_loop(close_event_loop):
            await asyncio.sleep(0)
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        ["*An exception occurred during teardown of an asyncio.Runner*"]
    )


def test_contextvars_restored_when_pending_task_warning_becomes_error(
    pytester: Pytester,
):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        filterwarnings =
            error::pytest_asyncio.PendingTaskWarning
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        from contextvars import ContextVar
        import pytest
        import pytest_asyncio

        _var = ContextVar("test_var")

        @pytest_asyncio.fixture
        async def leaky_ctx_fixture():
            _var.set("fixture_value")
            asyncio.create_task(asyncio.sleep(3600), name="ctx-leak")
            yield

        @pytest.mark.asyncio
        async def test_first(leaky_ctx_fixture):
            assert _var.get() == "fixture_value"

        def test_second():
            with pytest.raises(LookupError):
                _var.get()
        """))
    result = pytester.runpytest("--asyncio-mode=strict")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*ERROR at teardown of test_first*", "*ctx-leak*"])


def test_orphan_task_without_tracked_owner_caught_at_loop_close(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = module
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest
        import pytest_asyncio

        @pytest_asyncio.fixture(scope="module", loop_scope="module")
        async def mod_loop():
            return asyncio.get_running_loop()

        @pytest.fixture(scope="module")
        def sync_orphan_creator(mod_loop):
            mod_loop.create_task(asyncio.sleep(3600), name="orphan-task")

        @pytest.mark.asyncio(loop_scope="module")
        async def test_uses_orphan(sync_orphan_creator):
            await asyncio.sleep(0)
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(
        [
            "*PendingTaskWarning: 1 asyncio task remained pending when the "
            "module-scoped event loop closed:*",
            "*orphan-task*",
        ]
    )


def test_hypothesis_async_test_leaking_task_warns(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        from hypothesis import given, settings, strategies as st
        import pytest

        @pytest.mark.asyncio
        @settings(max_examples=2)
        @given(x=st.integers())
        async def test_hypothesis_leak(x):
            asyncio.create_task(asyncio.sleep(3600), name=f"hyp-leak-{x}")
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*hyp-leak-*"])


def test_custom_loop_factory_preserves_existing_task_factory(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makeconftest(dedent("""\
        import asyncio

        def custom_loop_factory():
            loop = asyncio.new_event_loop()

            def tagged_task_factory(loop, coro, **kwargs):
                task = asyncio.Task(coro, loop=loop, **kwargs)
                task.custom_factory_used = True
                return task

            loop.set_task_factory(tagged_task_factory)
            return loop

        def pytest_asyncio_loop_factories(config, item):
            return {"custom": custom_loop_factory}
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_custom_factory_preserved():
            task = asyncio.create_task(asyncio.sleep(3600), name="preserved-leak")
            assert getattr(task, "custom_factory_used", False) is True
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*preserved-leak*"])


@pytest.mark.skipif(
    sys.version_info < (3, 12),
    reason="asyncio.eager_task_factory was added in Python 3.12",
)
def test_custom_loop_factory_with_eager_task_factory(pytester: Pytester):
    pytester.makeini(dedent("""\
        [pytest]
        asyncio_default_fixture_loop_scope = function
        asyncio_warn_on_pending_tasks = true
        """))
    pytester.makeconftest(dedent("""\
        import asyncio

        def eager_loop_factory():
            loop = asyncio.new_event_loop()
            loop.set_task_factory(asyncio.eager_task_factory)
            return loop

        def pytest_asyncio_loop_factories(config, item):
            return {"eager": eager_loop_factory}
        """))
    pytester.makepyfile(dedent("""\
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_eager_factory_leak():
            started = False

            async def bg():
                nonlocal started
                started = True
                await asyncio.sleep(3600)

            asyncio.create_task(bg(), name="eager-leak")
            assert started is True
        """))
    result = pytester.runpytest("--asyncio-mode=strict", "-W", "default")
    result.assert_outcomes(passed=1, warnings=1)
    result.stdout.fnmatch_lines(["*PendingTaskWarning*", "*eager-leak*"])
