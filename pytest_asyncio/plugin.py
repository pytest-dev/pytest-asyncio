"""pytest-asyncio implementation."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import enum
import functools
import inspect
import socket
import sys
import traceback
import warnings
import weakref
from asyncio import AbstractEventLoop, Runner
from collections.abc import (
    AsyncGenerator as AsyncGeneratorABC,
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine as CoroutineABC,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from types import AsyncGeneratorType, CoroutineType
from typing import (
    Any,
    Literal,
    ParamSpec,
    TypeAlias,
    TypeVar,
    overload,
)

import pluggy
import pytest
from _pytest.fixtures import resolve_fixture_function
from _pytest.scope import Scope
from pytest import (
    Config,
    FixtureDef,
    FixtureRequest,
    Function,
    Item,
    Mark,
    MonkeyPatch,
    Parser,
    PytestCollectionWarning,
    PytestDeprecationWarning,
    PytestPluginManager,
)

_ScopeName = Literal["session", "package", "module", "class", "function"]
_R = TypeVar("_R", bound=Awaitable | AsyncIterable | AsyncIterator)
_P = ParamSpec("_P")
_T = TypeVar("_T")
FixtureFunction = Callable[_P, _R]
LoopFactory: TypeAlias = Callable[[], AbstractEventLoop]


class PytestAsyncioError(Exception):
    """Base class for exceptions raised by pytest-asyncio"""


class PendingTaskWarning(RuntimeWarning):
    """Warning emitted when asyncio tasks remain pending after teardown."""


class _TaskOwner:
    """Identifies the test or fixture execution that created asyncio tasks."""

    __slots__ = ("description",)

    def __init__(self, description: str) -> None:
        self.description = description


_CURRENT_TASK_OWNER: contextvars.ContextVar[_TaskOwner | None] = (
    contextvars.ContextVar("_pytest_asyncio_task_owner", default=None)
)
_IN_ASYNCGEN_FINALIZER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_pytest_asyncio_in_asyncgen_finalizer", default=False
)
_INTERNAL_CONTEXT_VARS: frozenset[contextvars.ContextVar[Any]] = frozenset(
    {_CURRENT_TASK_OWNER, _IN_ASYNCGEN_FINALIZER}
)


def _format_pending_tasks_warning(
    tasks: Collection[asyncio.Task[Any]],
    when: str,
) -> str:
    sorted_tasks = sorted(tasks, key=lambda task: (task.get_name(), repr(task)))
    count = len(sorted_tasks)
    noun = "task" if count == 1 else "tasks"
    formatted_tasks = "\n".join(f"  {task!r}" for task in sorted_tasks)
    return f"{count} asyncio {noun} remained pending {when}:\n{formatted_tasks}"


class _PendingTaskTracker:
    """Tracks task ownership and reports unfinished tasks on an asyncio.Runner."""

    def __init__(self, runner: Runner, scope: _ScopeName) -> None:
        self._runner = runner
        self._scope = scope
        self._task_owners: weakref.WeakKeyDictionary[asyncio.Task[Any], _TaskOwner] = (
            weakref.WeakKeyDictionary()
        )
        self._finalizer_tasks: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()
        self._reported_tasks: weakref.WeakSet[asyncio.Task[Any]] = weakref.WeakSet()

    def install(self) -> None:
        loop = self._runner.get_loop()
        prev_factory = loop.get_task_factory()

        def _tracking_task_factory(
            task_loop: AbstractEventLoop,
            coro: Any,
            **kwargs: Any,
        ) -> asyncio.Future[Any]:
            if prev_factory is not None:
                task = prev_factory(task_loop, coro, **kwargs)
            else:
                task = asyncio.Task(coro, loop=task_loop, **kwargs)
            if isinstance(task, asyncio.Task):
                ctx = kwargs.get("context")
                owner = (
                    ctx.get(_CURRENT_TASK_OWNER)
                    if ctx is not None
                    else _CURRENT_TASK_OWNER.get()
                )
                if owner is not None:
                    self._task_owners[task] = owner
                is_finalizer = (
                    ctx.get(_IN_ASYNCGEN_FINALIZER)
                    if ctx is not None
                    else _IN_ASYNCGEN_FINALIZER.get()
                )
                if is_finalizer:
                    self._finalizer_tasks.add(task)
            try:
                return task
            finally:
                del task

        loop.set_task_factory(_tracking_task_factory)

    def _get_task_owner(self, task: asyncio.Task[Any]) -> _TaskOwner | None:
        owner = self._task_owners.get(task)
        if owner is not None:
            return owner
        # Python 3.12+ fallback if user code replaced loop.set_task_factory().
        get_context = getattr(task, "get_context", None)
        if get_context is not None:
            return get_context().get(_CURRENT_TASK_OWNER)
        return None

    def _collect_leaked_tasks(
        self,
        *,
        owner: _TaskOwner | None = None,
        filter_by_owner: bool = False,
    ) -> set[asyncio.Task[Any]]:
        loop = self._runner.get_loop()
        if loop.is_closed():
            return set()

        def _matches(task: asyncio.Task[Any]) -> bool:
            if task.done() or task in self._reported_tasks:
                return False
            if filter_by_owner:
                return self._get_task_owner(task) is owner
            return True

        pending = {task for task in asyncio.all_tasks(loop) if _matches(task)}
        if not pending:
            return set()

        fin_pending = {task for task in pending if task in self._finalizer_tasks}
        leaked = pending - fin_pending

        if fin_pending:
            # Give GC-scheduled async generator finalizers one loop turn so clean
            # async generators finish without false positives, while hanging
            # finalizers or tasks spawned during finalization are still detected.
            self._runner.run(asyncio.sleep(0))
            if not loop.is_closed():
                for task in asyncio.all_tasks(loop):
                    if _matches(task):
                        leaked.add(task)

        return leaked

    def check_owner(self, owner: _TaskOwner) -> None:
        leaked = self._collect_leaked_tasks(owner=owner, filter_by_owner=True)
        if not leaked:
            return
        self._reported_tasks.update(leaked)
        warnings.warn(
            _format_pending_tasks_warning(leaked, f"after {owner.description}"),
            PendingTaskWarning,
        )

    def collect_remaining_warnings(self) -> list[str]:
        leaked = self._collect_leaked_tasks(filter_by_owner=False)
        if not leaked:
            return []
        self._reported_tasks.update(leaked)

        by_owner: dict[_TaskOwner | None, list[asyncio.Task[Any]]] = {}
        for task in leaked:
            by_owner.setdefault(self._get_task_owner(task), []).append(task)

        messages: list[str] = []
        for owner, tasks in by_owner.items():
            when = (
                f"after {owner.description}"
                if owner is not None
                else f"when the {self._scope}-scoped event loop closed"
            )
            messages.append(_format_pending_tasks_warning(tasks, when))
        return messages


_RUNNER_TASK_TRACKERS: weakref.WeakKeyDictionary[Runner, _PendingTaskTracker] = (
    weakref.WeakKeyDictionary()
)


def _run_with_task_owner(
    runner: Runner,
    coro: CoroutineABC[Any, Any, _T],
    context: contextvars.Context,
    owner: _TaskOwner | None,
) -> _T:
    if owner is None:
        return runner.run(coro, context=context)

    async def _tracked() -> _T:
        owner_token = _CURRENT_TASK_OWNER.set(owner)
        hooks = sys.get_asyncgen_hooks()
        orig_finalizer = hooks.finalizer
        if orig_finalizer is not None:

            def _wrapped_finalizer(agen: AsyncGeneratorABC[Any, Any]) -> None:
                fin_token = _IN_ASYNCGEN_FINALIZER.set(True)
                try:
                    orig_finalizer(agen)
                finally:
                    _IN_ASYNCGEN_FINALIZER.reset(fin_token)

            sys.set_asyncgen_hooks(
                firstiter=hooks.firstiter,
                finalizer=_wrapped_finalizer,
            )
        try:
            return await coro
        finally:
            if orig_finalizer is not None:
                sys.set_asyncgen_hooks(
                    firstiter=hooks.firstiter,
                    finalizer=orig_finalizer,
                )
            _CURRENT_TASK_OWNER.reset(owner_token)

    return runner.run(_tracked(), context=context)


class Mode(str, enum.Enum):
    AUTO = "auto"
    STRICT = "strict"


hookspec = pluggy.HookspecMarker("pytest")


class PytestAsyncioSpecs:
    @hookspec(firstresult=True)
    def pytest_asyncio_loop_factories(
        self,
        config: Config,
        item: Item,
    ) -> Mapping[str, LoopFactory] | None:
        raise NotImplementedError  # pragma: no cover


ASYNCIO_MODE_HELP = """\
'auto' - for automatically handling all async functions by the plugin
'strict' - for autoprocessing disabling (useful if different async frameworks \
should be tested together, e.g. \
both pytest-asyncio and pytest-trio are used in the same project)
"""


def pytest_addoption(parser: Parser, pluginmanager: PytestPluginManager) -> None:
    pluginmanager.add_hookspecs(PytestAsyncioSpecs)
    group = parser.getgroup("asyncio")
    group.addoption(
        "--asyncio-mode",
        dest="asyncio_mode",
        default=None,
        metavar="MODE",
        help=ASYNCIO_MODE_HELP,
    )
    group.addoption(
        "--asyncio-debug",
        dest="asyncio_debug",
        action="store_true",
        default=None,
        help="enable asyncio debug mode for the default event loop",
    )
    group.addoption(
        "--asyncio-warn-on-pending-tasks",
        dest="asyncio_warn_on_pending_tasks",
        action="store_true",
        default=None,
        help="emit a warning if asyncio tasks remain pending after teardown",
    )
    parser.addini(
        "asyncio_mode",
        help="default value for --asyncio-mode",
        default="strict",
    )
    parser.addini(
        "asyncio_debug",
        help="enable asyncio debug mode for the default event loop",
        type="bool",
        default="false",
    )
    parser.addini(
        "asyncio_warn_on_pending_tasks",
        help="emit a warning if asyncio tasks remain pending after teardown",
        type="bool",
        default="false",
    )
    parser.addini(
        "asyncio_default_fixture_loop_scope",
        type="string",
        help="default scope of the asyncio event loop used to execute async fixtures",
        default=None,
    )
    parser.addini(
        "asyncio_default_test_loop_scope",
        type="string",
        help="default scope of the asyncio event loop used to execute tests",
        default="function",
    )


@overload
def fixture(
    fixture_function: FixtureFunction[_P, _R],
    *,
    scope: _ScopeName | Callable[[str, Config], _ScopeName] = ...,
    loop_scope: _ScopeName | None = ...,
    params: Iterable[object] | None = ...,
    autouse: bool = ...,
    ids: (
        Iterable[str | float | int | bool | None]
        | Callable[[Any], object | None]
        | None
    ) = ...,
    name: str | None = ...,
) -> FixtureFunction[_P, _R]: ...


@overload
def fixture(
    fixture_function: None = ...,
    *,
    scope: _ScopeName | Callable[[str, Config], _ScopeName] = ...,
    loop_scope: _ScopeName | None = ...,
    params: Iterable[object] | None = ...,
    autouse: bool = ...,
    ids: (
        Iterable[str | float | int | bool | None]
        | Callable[[Any], object | None]
        | None
    ) = ...,
    name: str | None = None,
) -> Callable[[FixtureFunction[_P, _R]], FixtureFunction[_P, _R]]: ...


def fixture(
    fixture_function: FixtureFunction[_P, _R] | None = None,
    loop_scope: _ScopeName | None = None,
    **kwargs: Any,
) -> (
    FixtureFunction[_P, _R]
    | Callable[[FixtureFunction[_P, _R]], FixtureFunction[_P, _R]]
):
    if fixture_function is not None:
        _make_asyncio_fixture_function(fixture_function, loop_scope)
        return pytest.fixture(fixture_function, **kwargs)

    else:

        @functools.wraps(fixture)
        def inner(fixture_function: FixtureFunction[_P, _R]) -> FixtureFunction[_P, _R]:
            return fixture(fixture_function, loop_scope=loop_scope, **kwargs)

        return inner


def _is_asyncio_fixture_function(obj: Any) -> bool:
    obj = getattr(obj, "__func__", obj)  # instance method maybe?
    return getattr(obj, "_force_asyncio_fixture", False)


def _make_asyncio_fixture_function(obj: Any, loop_scope: _ScopeName | None) -> None:
    if hasattr(obj, "__func__"):
        # instance method, check the function object
        obj = obj.__func__
    obj._force_asyncio_fixture = True
    obj._loop_scope = loop_scope


def _is_coroutine_or_asyncgen(obj: Any) -> bool:
    return inspect.iscoroutinefunction(obj) or inspect.isasyncgenfunction(obj)


def _get_asyncio_mode(config: Config) -> Mode:
    val = config.getoption("asyncio_mode")
    if val is None:
        val = config.getini("asyncio_mode")
    try:
        return Mode(val)
    except ValueError as e:
        modes = ", ".join(m.value for m in Mode)
        raise pytest.UsageError(
            f"{val!r} is not a valid asyncio_mode. Valid modes: {modes}."
        ) from e


def _get_asyncio_debug(config: Config) -> bool:
    val = config.getoption("asyncio_debug")
    if val is None:
        val = config.getini("asyncio_debug")

    if isinstance(val, bool):
        return val
    else:
        return val == "true"


def _get_warn_on_pending_tasks(config: Config) -> bool:
    val = config.getoption("asyncio_warn_on_pending_tasks")
    if val is None:
        val = config.getini("asyncio_warn_on_pending_tasks")

    if isinstance(val, bool):
        return val
    else:
        return val == "true"


_INVALID_LOOP_FACTORIES = """\
pytest_asyncio_loop_factories must return a non-empty mapping of \
factory names to callables.
"""


def _collect_hook_loop_factories(
    config: Config,
    item: Item,
) -> dict[str, LoopFactory] | None:
    hook_caller = item.ihook.pytest_asyncio_loop_factories
    if not hook_caller.get_hookimpls():
        return None

    result = hook_caller(config=config, item=item)
    if result is None or not isinstance(result, Mapping):
        raise pytest.UsageError(_INVALID_LOOP_FACTORIES)
    # Copy into an isolated snapshot so later mutations of the hook's
    # original container do not affect parametrization.
    factories = dict(result)
    if not factories or any(
        not isinstance(name, str) or not name or not callable(factory)
        for name, factory in factories.items()
    ):
        raise pytest.UsageError(_INVALID_LOOP_FACTORIES)
    return factories


_MATCH_FIXTURE_SCOPE = "fixture-scope"

_DEFAULT_FIXTURE_LOOP_SCOPE_UNSET = """\
The configuration option "asyncio_default_fixture_loop_scope" is unset.
The event loop scope for asynchronous fixtures will default to the fixture \
scope. Future versions of pytest-asyncio will default the loop scope for asynchronous \
fixtures to "function" scope. Set the default fixture loop scope explicitly in order \
to avoid unexpected behavior in the future. Valid fixture loop scopes are: \
"function", "class", "module", "package", "session". Set it to "fixture-scope" to \
keep the current behavior.
"""


def _validate_scope(scope: str | None, option_name: str) -> None:
    if scope is None:
        return
    valid_scopes = [s.value for s in Scope]
    if scope not in valid_scopes:
        raise pytest.UsageError(
            f"{scope!r} is not a valid {option_name}. "
            f"Valid scopes are: {', '.join(valid_scopes)}."
        )


def pytest_configure(config: Config) -> None:
    default_fixture_loop_scope = config.getini("asyncio_default_fixture_loop_scope")
    if default_fixture_loop_scope != _MATCH_FIXTURE_SCOPE:
        _validate_scope(
            default_fixture_loop_scope, "asyncio_default_fixture_loop_scope"
        )
    if not default_fixture_loop_scope:
        warnings.warn(PytestDeprecationWarning(_DEFAULT_FIXTURE_LOOP_SCOPE_UNSET))

    default_test_loop_scope = config.getini("asyncio_default_test_loop_scope")
    _validate_scope(default_test_loop_scope, "asyncio_default_test_loop_scope")
    config.addinivalue_line(
        "markers",
        "asyncio: "
        "mark the test as a coroutine, it will be "
        "run using an asyncio event loop",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_report_header(config: Config) -> list[str]:
    """Add asyncio config to pytest header."""
    mode = _get_asyncio_mode(config)
    debug = _get_asyncio_debug(config)
    warn_on_pending_tasks = _get_warn_on_pending_tasks(config)
    default_fixture_loop_scope = config.getini("asyncio_default_fixture_loop_scope")
    default_test_loop_scope = _get_default_test_loop_scope(config)
    header = [
        f"mode={mode}",
        f"debug={debug}",
        f"warn_on_pending_tasks={warn_on_pending_tasks}",
        f"asyncio_default_fixture_loop_scope={default_fixture_loop_scope}",
        f"asyncio_default_test_loop_scope={default_test_loop_scope}",
    ]
    return [
        "asyncio: " + ", ".join(header),
    ]


def _fixture_synchronizer(
    fixturedef: FixtureDef, runner: Runner, request: FixtureRequest
) -> Callable:
    """Returns a synchronous function evaluating the specified fixture."""
    fixture_function = resolve_fixture_function(fixturedef, request)
    if inspect.isasyncgenfunction(fixturedef.func):
        return _wrap_asyncgen_fixture(fixture_function, runner, request)  # type: ignore[arg-type]
    elif inspect.iscoroutinefunction(fixturedef.func):
        return _wrap_async_fixture(fixture_function, runner, request)  # type: ignore[arg-type]
    elif inspect.isgeneratorfunction(fixturedef.func):
        return _wrap_syncgen_fixture(fixture_function, runner, request)  # type: ignore[arg-type]
    else:
        return _wrap_sync_fixture(fixture_function, runner, request)  # type: ignore[arg-type]


SyncGenFixtureParams = ParamSpec("SyncGenFixtureParams")
SyncGenFixtureYieldType = TypeVar("SyncGenFixtureYieldType")


def _wrap_syncgen_fixture(
    fixture_function: Callable[
        SyncGenFixtureParams, Generator[SyncGenFixtureYieldType]
    ],
    runner: Runner,
    request: FixtureRequest,
) -> Callable[SyncGenFixtureParams, Generator[SyncGenFixtureYieldType]]:
    tracker = _RUNNER_TASK_TRACKERS.get(runner)
    owner = (
        _TaskOwner(
            f"teardown of {request.scope}-scoped fixture {request.fixturename!r}"
        )
        if tracker is not None
        else None
    )

    @functools.wraps(fixture_function)
    def _syncgen_fixture_wrapper(
        *args: SyncGenFixtureParams.args,
        **kwargs: SyncGenFixtureParams.kwargs,
    ) -> Generator[SyncGenFixtureYieldType]:
        if tracker is None or owner is None:
            with _temporary_event_loop(runner.get_loop()):
                yield from fixture_function(*args, **kwargs)
            return

        gen = fixture_function(*args, **kwargs)
        with _temporary_event_loop(runner.get_loop()):
            while True:
                token = _CURRENT_TASK_OWNER.set(owner)
                try:
                    value = next(gen)
                except StopIteration:
                    break
                finally:
                    _CURRENT_TASK_OWNER.reset(token)
                yield value
        tracker.check_owner(owner)

    return _syncgen_fixture_wrapper


SyncFixtureParams = ParamSpec("SyncFixtureParams")
SyncFixtureReturnType = TypeVar("SyncFixtureReturnType")


def _wrap_sync_fixture(
    fixture_function: Callable[SyncFixtureParams, SyncFixtureReturnType],
    runner: Runner,
    request: FixtureRequest,
) -> Callable[SyncFixtureParams, SyncFixtureReturnType]:
    tracker = _RUNNER_TASK_TRACKERS.get(runner)
    owner = (
        _TaskOwner(
            f"teardown of {request.scope}-scoped fixture {request.fixturename!r}"
        )
        if tracker is not None
        else None
    )

    @functools.wraps(fixture_function)
    def _sync_fixture_wrapper(
        *args: SyncFixtureParams.args,
        **kwargs: SyncFixtureParams.kwargs,
    ) -> SyncFixtureReturnType:
        if tracker is None or owner is None:
            with _temporary_event_loop(runner.get_loop()):
                return fixture_function(*args, **kwargs)

        request.addfinalizer(functools.partial(tracker.check_owner, owner))
        with _temporary_event_loop(runner.get_loop()):
            token = _CURRENT_TASK_OWNER.set(owner)
            try:
                return fixture_function(*args, **kwargs)
            finally:
                _CURRENT_TASK_OWNER.reset(token)

    return _sync_fixture_wrapper


def _cancelled_fixture_error(
    phase: Literal["setup", "teardown"],
    request: FixtureRequest,
) -> PytestAsyncioError:
    """
    Return the error to raise instead of a fixture's CancelledError.

    CancelledError is not an Exception subclass, so pytest does not
    handle it like other fixture errors: it does not cache it as a setup
    error, and it does not run a node's remaining finalizers after one
    is raised during teardown.
    """
    return PytestAsyncioError(
        f"The {phase} of async fixture {request.fixturename!r} was cancelled."
    )


AsyncGenFixtureParams = ParamSpec("AsyncGenFixtureParams")
AsyncGenFixtureYieldType = TypeVar("AsyncGenFixtureYieldType")


def _wrap_asyncgen_fixture(
    fixture_function: Callable[
        AsyncGenFixtureParams, AsyncGeneratorType[AsyncGenFixtureYieldType, Any]
    ],
    runner: Runner,
    request: FixtureRequest,
) -> Callable[AsyncGenFixtureParams, AsyncGenFixtureYieldType]:
    tracker = _RUNNER_TASK_TRACKERS.get(runner)
    owner = (
        _TaskOwner(
            f"teardown of {request.scope}-scoped fixture {request.fixturename!r}"
        )
        if tracker is not None
        else None
    )

    @functools.wraps(fixture_function)
    def _asyncgen_fixture_wrapper(
        *args: AsyncGenFixtureParams.args,
        **kwargs: AsyncGenFixtureParams.kwargs,
    ):
        gen_obj = fixture_function(*args, **kwargs)

        async def setup():
            res = await gen_obj.__anext__()
            return res

        context = contextvars.copy_context()
        try:
            result = _run_with_task_owner(runner, setup(), context, owner)
        except asyncio.CancelledError as e:
            raise _cancelled_fixture_error("setup", request) from e

        reset_contextvars = _apply_contextvar_changes(context)

        def finalizer() -> None:
            """Yield again, to finalize."""

            async def async_finalizer() -> None:
                try:
                    await gen_obj.__anext__()
                except StopAsyncIteration:
                    pass
                else:
                    msg = "Async generator fixture didn't stop."
                    msg += "Yield only once."
                    raise ValueError(msg)

            try:
                _run_with_task_owner(runner, async_finalizer(), context, owner)
            except asyncio.CancelledError as e:
                raise _cancelled_fixture_error("teardown", request) from e
            finally:
                if reset_contextvars is not None:
                    reset_contextvars()
            if tracker is not None and owner is not None:
                tracker.check_owner(owner)

        request.addfinalizer(finalizer)
        return result

    return _asyncgen_fixture_wrapper


AsyncFixtureParams = ParamSpec("AsyncFixtureParams")
AsyncFixtureReturnType = TypeVar("AsyncFixtureReturnType")


def _wrap_async_fixture(
    fixture_function: Callable[
        AsyncFixtureParams, CoroutineType[Any, Any, AsyncFixtureReturnType]
    ],
    runner: Runner,
    request: FixtureRequest,
) -> Callable[AsyncFixtureParams, AsyncFixtureReturnType]:
    tracker = _RUNNER_TASK_TRACKERS.get(runner)
    owner = (
        _TaskOwner(
            f"teardown of {request.scope}-scoped fixture {request.fixturename!r}"
        )
        if tracker is not None
        else None
    )

    @functools.wraps(fixture_function)
    def _async_fixture_wrapper(
        *args: AsyncFixtureParams.args,
        **kwargs: AsyncFixtureParams.kwargs,
    ):
        async def setup():
            res = await fixture_function(*args, **kwargs)
            return res

        context = contextvars.copy_context()
        try:
            result = _run_with_task_owner(runner, setup(), context, owner)
        except asyncio.CancelledError as e:
            raise _cancelled_fixture_error("setup", request) from e

        if tracker is not None and owner is not None:
            request.addfinalizer(functools.partial(tracker.check_owner, owner))

        # Copy the context vars modified by the setup task into the current
        # context, and (if needed) add a finalizer to reset them.
        #
        # Note that this is slightly different from the behavior of a non-async
        # fixture, which would rely on the fixture author to add a finalizer
        # to reset the variables. In this case, the author of the fixture can't
        # write such a finalizer because they have no way to capture the Context
        # in which the setup function was run, so we need to do it for them.
        reset_contextvars = _apply_contextvar_changes(context)
        if reset_contextvars is not None:
            request.addfinalizer(reset_contextvars)

        return result

    return _async_fixture_wrapper


def _apply_contextvar_changes(
    context: contextvars.Context,
) -> Callable[[], None] | None:
    """
    Copy contextvar changes from the given context to the current context.

    If any contextvars were modified by the fixture, return a finalizer that
    will restore them.
    """
    context_tokens = []
    for var in context:
        if var in _INTERNAL_CONTEXT_VARS:
            continue
        try:
            if var.get() is context.get(var):
                # This variable is not modified, so leave it as-is.
                continue
        except LookupError:
            # This variable isn't yet set in the current context at all.
            pass
        token = var.set(context.get(var))
        context_tokens.append((var, token))

    if not context_tokens:
        return None

    def restore_contextvars():
        while context_tokens:
            var, token = context_tokens.pop()
            var.reset(token)

    return restore_contextvars


class PytestAsyncioFunction(Function):
    """Base class for all test functions managed by pytest-asyncio."""

    @classmethod
    def item_subclass_for(cls, item: Function, /) -> type[PytestAsyncioFunction] | None:
        """
        Returns a subclass of PytestAsyncioFunction if there is a specialized subclass
        for the specified function item.

        Return None if no specialized subclass exists for the specified item.
        """
        for subclass in cls.__subclasses__():
            if subclass._can_substitute(item):
                return subclass
        return None

    @classmethod
    def _from_function(cls, function: Function, /) -> Function:
        """
        Instantiates this specific PytestAsyncioFunction type from the specified
        Function item.
        """
        assert function.get_closest_marker("asyncio")
        assert function.parent is not None
        subclass_instance = cls.from_parent(
            function.parent,
            name=function.name,
            callspec=getattr(function, "callspec", None),
            callobj=function.obj,
            fixtureinfo=function._fixtureinfo,
            keywords=function.keywords,
            originalname=function.originalname,
        )
        subclass_instance.own_markers = function.own_markers
        assert subclass_instance.own_markers == function.own_markers
        return subclass_instance

    @staticmethod
    def _can_substitute(item: Function) -> bool:
        """Returns whether the specified function can be replaced by this class"""
        raise NotImplementedError()

    def setup(self) -> None:
        runner_fixture_id = f"_{self._loop_scope}_scoped_runner"
        if runner_fixture_id not in self.fixturenames:
            self.fixturenames.append(runner_fixture_id)
        # When loop factories are configured, resolve the loop factory
        # fixture early so that a factory variant change cascades cache
        # invalidation before any async fixture checks its cache.
        hook_caller = self.config.hook.pytest_asyncio_loop_factories
        if hook_caller.get_hookimpls():
            _ = self._request.getfixturevalue(_asyncio_loop_factory.__name__)
        return super().setup()

    def runtest(self) -> None:
        runner_fixture_id = f"_{self._loop_scope}_scoped_runner"
        runner = self._request.getfixturevalue(runner_fixture_id)
        tracker = _RUNNER_TASK_TRACKERS.get(runner)
        owner = (
            _TaskOwner(f"test {self.nodeid!r} finished")
            if tracker is not None
            else None
        )
        self._pending_task_check: tuple[_PendingTaskTracker, _TaskOwner] | None = (
            (tracker, owner) if tracker is not None and owner is not None else None
        )
        context = contextvars.copy_context()
        synchronized_obj = _synchronize_coroutine(
            getattr(*self._synchronization_target_attr), runner, context, owner
        )
        with MonkeyPatch.context() as c:
            c.setattr(*self._synchronization_target_attr, synchronized_obj)
            super().runtest()

    def teardown(self) -> None:
        super().teardown()
        pending_task_check = getattr(self, "_pending_task_check", None)
        if pending_task_check is not None and self._loop_scope != "function":
            tracker, owner = pending_task_check
            tracker.check_owner(owner)

    @functools.cached_property
    def _loop_scope(self) -> _ScopeName:
        """
        Return the scope of the asyncio event loop this item is run in.

        The effective scope is determined lazily. It is identical to to the
        `loop_scope` value of the closest `asyncio` pytest marker. If no such
        marker is present, the the loop scope is determined by the configuration
        value of `asyncio_default_test_loop_scope`, instead.
        """
        marker = self.get_closest_marker("asyncio")
        assert marker is not None
        default_loop_scope = _get_default_test_loop_scope(self.config)
        loop_scope, _ = _parse_asyncio_marker(marker, self.nodeid)
        if loop_scope is None:
            return default_loop_scope
        else:
            return loop_scope

    @property
    def _synchronization_target_attr(self) -> tuple[object, str]:
        """
        Return the coroutine that needs to be synchronized during the test run.

        This method is intended to be overwritten by subclasses when they need to apply
        the coroutine synchronizer to a value that's different from self.obj
        e.g. the AsyncHypothesisTest subclass.
        """
        return self, "obj"


class Coroutine(PytestAsyncioFunction):
    """Pytest item created by a coroutine"""

    @staticmethod
    def _can_substitute(item: Function) -> bool:
        func = item.obj
        return inspect.iscoroutinefunction(func)


class AsyncGenerator(PytestAsyncioFunction):
    """Pytest item created by an asynchronous generator"""

    @staticmethod
    def _can_substitute(item: Function) -> bool:
        func = item.obj
        return inspect.isasyncgenfunction(func)

    @classmethod
    def _from_function(cls, function: Function, /) -> Function:
        async_gen_item = super()._from_function(function)
        unsupported_item_type_message = (
            f"Tests based on asynchronous generators are not supported. "
            f"{function.name} will be ignored."
        )
        async_gen_item.warn(PytestCollectionWarning(unsupported_item_type_message))
        async_gen_item.add_marker(
            pytest.mark.xfail(run=False, reason=unsupported_item_type_message)
        )
        return async_gen_item


class AsyncStaticMethod(PytestAsyncioFunction):
    """
    Pytest item that is a coroutine or an asynchronous generator
    decorated with staticmethod
    """

    @staticmethod
    def _can_substitute(item: Function) -> bool:
        func = item.obj
        return isinstance(func, staticmethod) and _is_coroutine_or_asyncgen(
            func.__func__
        )


class AsyncHypothesisTest(PytestAsyncioFunction):
    """
    Pytest item that is coroutine or an asynchronous generator decorated by
    @hypothesis.given.
    """

    def setup(self) -> None:
        if not getattr(self.obj, "hypothesis", False) and getattr(
            self.obj, "is_hypothesis_test", False
        ):
            pytest.fail(
                f"test function `{self!r}` is using Hypothesis, but pytest-asyncio "
                "only works with Hypothesis 3.64.0 or later."
            )
        return super().setup()

    @staticmethod
    def _can_substitute(item: Function) -> bool:
        func = item.obj
        return (
            getattr(func, "is_hypothesis_test", False)  # type: ignore[return-value]
            and getattr(func, "hypothesis", None)
            and inspect.iscoroutinefunction(func.hypothesis.inner_test)
        )

    @property
    def _synchronization_target_attr(self) -> tuple[object, str]:
        return self.obj.hypothesis, "inner_test"


def _resolve_asyncio_marker(item: Function) -> Mark | None:
    marker = item.get_closest_marker("asyncio")
    if marker is not None:
        return marker
    if _get_asyncio_mode(item.config) == Mode.AUTO:
        item.add_marker("asyncio")
        return item.get_closest_marker("asyncio")
    return None


# The function name needs to start with "pytest_"
# see https://github.com/pytest-dev/pytest/issues/11307
@pytest.hookimpl(specname="pytest_pycollect_makeitem", hookwrapper=True)
def pytest_pycollect_makeitem_convert_async_functions_to_subclass(
    collector: pytest.Module | pytest.Class, name: str, obj: object
) -> Generator[None, pluggy.Result, None]:
    """
    Converts coroutines and async generators collected as pytest.Functions
    to AsyncFunction items.
    """
    hook_result = yield
    try:
        node_or_list_of_nodes: (
            pytest.Item | pytest.Collector | list[pytest.Item | pytest.Collector] | None
        ) = hook_result.get_result()
    except BaseException as e:
        hook_result.force_exception(e)
        return
    if not node_or_list_of_nodes:
        return
    if isinstance(node_or_list_of_nodes, Sequence):
        node_iterator = iter(node_or_list_of_nodes)
    else:
        # Treat single node as a single-element iterable
        node_iterator = iter((node_or_list_of_nodes,))
    updated_node_collection = []
    for node in node_iterator:
        updated_item = node
        if isinstance(node, Function):
            specialized_item_class = PytestAsyncioFunction.item_subclass_for(node)
            if (
                specialized_item_class is not None
                and _resolve_asyncio_marker(node) is not None
            ):
                updated_item = specialized_item_class._from_function(node)
        updated_node_collection.append(updated_item)
    hook_result.force_result(updated_node_collection)


@pytest.hookimpl(tryfirst=True)
def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    specialized_item_class = PytestAsyncioFunction.item_subclass_for(
        metafunc.definition
    )
    if specialized_item_class is None:
        return

    asyncio_marker = _resolve_asyncio_marker(metafunc.definition)
    if asyncio_marker is None:
        return
    nodeid = metafunc.definition.nodeid
    marker_loop_scope, marker_selected_factory_names = _parse_asyncio_marker(
        asyncio_marker,
        nodeid,
    )

    hook_factories = _collect_hook_loop_factories(metafunc.config, metafunc.definition)
    if hook_factories is None:
        if marker_selected_factory_names is not None:
            msg = (
                f"{nodeid}: mark.asyncio 'loop_factories' requires at least one "
                "pytest_asyncio_loop_factories hook implementation."
            )
            pytest.fail(msg, pytrace=False)
        return

    factory_params: Collection[object]
    factory_ids: Collection[str]
    if marker_selected_factory_names is None:
        factory_params = hook_factories.values()
        factory_ids = hook_factories.keys()
    else:
        # Iterate in marker order to preserve explicit user selection
        # order.
        factory_ids = marker_selected_factory_names
        factory_params = [
            (
                hook_factories[name]
                if name in hook_factories
                else pytest.param(
                    None,
                    marks=pytest.mark.skip(
                        reason=(
                            f"Loop factory {name!r} is not available."
                            f" Available factories:"
                            f" {', '.join(hook_factories)}."
                        ),
                    ),
                )
            )
            for name in marker_selected_factory_names
        ]
    metafunc.fixturenames.append(_asyncio_loop_factory.__name__)
    default_loop_scope = _get_default_test_loop_scope(metafunc.config)
    loop_scope = marker_loop_scope or default_loop_scope
    hide_id = len(factory_ids) == 1
    metafunc.parametrize(
        _asyncio_loop_factory.__name__,
        factory_params,
        ids=(pytest.HIDDEN_PARAM,) if hide_id else factory_ids,
        indirect=True,
        scope=loop_scope,
    )


@contextlib.contextmanager
def _temporary_event_loop(loop: AbstractEventLoop) -> Iterator[None]:
    try:
        old_loop = _get_event_loop_no_warn()
    except RuntimeError:
        old_loop = None
    if old_loop is loop:
        yield
        return
    _set_event_loop(loop)
    try:
        yield
    finally:
        _set_event_loop(old_loop)


# _restore_event_loop_policy is required for Python versions before Python 3.16
# In Python 3.16, the asyncio policy system is removed and this function degrades
# to a no-op
if sys.version_info < (3, 16):

    @contextlib.contextmanager
    def _restore_event_loop_policy() -> Iterator[None]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            old_loop_policy = asyncio.get_event_loop_policy()
        try:
            yield
        finally:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                asyncio.set_event_loop_policy(old_loop_policy)

else:

    _restore_event_loop_policy = contextlib.nullcontext


def _get_event_loop_no_warn() -> asyncio.AbstractEventLoop:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return asyncio.get_event_loop()


def _set_event_loop(loop: AbstractEventLoop | None) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        asyncio.set_event_loop(loop)


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_pyfunc_call(pyfuncitem: Function) -> object | None:
    """Pytest hook called before a test case is run."""
    if pyfuncitem.get_closest_marker("asyncio") is not None:
        if is_async_test(pyfuncitem):
            asyncio_mode = _get_asyncio_mode(pyfuncitem.config)
            for fixname, fixtures in pyfuncitem._fixtureinfo.name2fixturedefs.items():
                # name2fixturedefs is a dict between fixture name and a list of matching
                # fixturedefs. The last entry in the list is closest and the one used.
                func = fixtures[-1].func
                if (
                    asyncio_mode == Mode.STRICT
                    and _is_coroutine_or_asyncgen(func)
                    and not _is_asyncio_fixture_function(func)
                ):
                    raise pytest.UsageError(
                        f"asyncio test {pyfuncitem.name!r} requested async "
                        "@pytest.fixture "
                        f"{fixname!r} in strict mode. "
                        "You might want to use @pytest_asyncio.fixture or switch "
                        "to auto mode. "
                    )
        else:
            pyfuncitem.warn(
                pytest.PytestWarning(
                    f"The test {pyfuncitem} is marked with '@pytest.mark.asyncio' "
                    "but it is not an async function. "
                    "Please remove the asyncio mark. "
                    "If the test is not marked explicitly, "
                    "check for global marks applied via 'pytestmark'."
                )
            )
    yield
    return None


def _synchronize_coroutine(
    func: Callable[..., CoroutineType],
    runner: asyncio.Runner,
    context: contextvars.Context,
    owner: _TaskOwner | None = None,
):
    """
    Return a sync wrapper around a coroutine executing it in the
    specified runner and context.
    """

    @functools.wraps(func)
    def inner(*args, **kwargs):
        coro = func(*args, **kwargs)
        _run_with_task_owner(runner, coro, context, owner)

    return inner


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef: FixtureDef, request) -> object | None:
    asyncio_mode = _get_asyncio_mode(request.config)
    if not _is_asyncio_fixture_function(fixturedef.func):
        if asyncio_mode == Mode.STRICT:
            # Ignore async fixtures without explicit asyncio mark in strict mode
            # This applies to pytest_trio fixtures, for example
            return (yield)
        if not _is_coroutine_or_asyncgen(fixturedef.func):
            return (yield)
    default_loop_scope = request.config.getini("asyncio_default_fixture_loop_scope")
    if default_loop_scope == _MATCH_FIXTURE_SCOPE:
        default_loop_scope = fixturedef.scope
    loop_scope = (
        getattr(fixturedef.func, "_loop_scope", None)
        or default_loop_scope
        or fixturedef.scope
    )
    runner_fixture_id = f"_{loop_scope}_scoped_runner"
    runner = request.getfixturevalue(runner_fixture_id)
    # Prevent the runner closing before the fixture's async teardown.
    runner_fixturedef = request._get_active_fixturedef(runner_fixture_id)
    runner_fixturedef.addfinalizer(
        functools.partial(fixturedef.finish, request=request)
    )
    synchronizer = _fixture_synchronizer(fixturedef, runner, request)
    _make_asyncio_fixture_function(synchronizer, loop_scope)
    with MonkeyPatch.context() as c:
        c.setattr(fixturedef, "func", synchronizer)
        hook_result = yield
    return hook_result


_INVALID_LOOP_FACTORIES_KWARG = """\
mark.asyncio 'loop_factories' must be a non-empty sequence of strings.\
"""


def _parse_asyncio_marker(
    asyncio_marker: Mark,
    nodeid: str,
) -> tuple[_ScopeName | None, Sequence[str] | None]:
    assert asyncio_marker.name == "asyncio"
    _validate_asyncio_marker(asyncio_marker, nodeid)
    scope = asyncio_marker.kwargs.get("loop_scope")
    if scope is not None:
        valid_scopes = [s.value for s in Scope]
        if scope not in valid_scopes:
            msg = (
                f"{nodeid}: mark.asyncio got an unexpected loop scope value {scope!r}. "
                f"Valid scopes are: {', '.join(valid_scopes)}."
            )
            pytest.fail(msg, pytrace=False)
    marker_value = asyncio_marker.kwargs.get("loop_factories")
    if marker_value is None:
        return scope, None
    if isinstance(marker_value, str) or not isinstance(marker_value, Sequence):
        pytest.fail(f"{nodeid}: {_INVALID_LOOP_FACTORIES_KWARG}", pytrace=False)
    if not marker_value or any(
        not isinstance(factory_name, str) or not factory_name
        for factory_name in marker_value
    ):
        pytest.fail(f"{nodeid}: {_INVALID_LOOP_FACTORIES_KWARG}", pytrace=False)
    return scope, marker_value


def _validate_asyncio_marker(asyncio_marker: Mark, nodeid: str) -> None:
    if asyncio_marker.args or (
        asyncio_marker.kwargs
        and set(asyncio_marker.kwargs) - {"loop_scope", "loop_factories"}
    ):
        msg = (
            f"{nodeid}: mark.asyncio accepts only keyword arguments 'loop_scope' and"
            " 'loop_factories'."
        )
        pytest.fail(msg, pytrace=False)


def _get_default_test_loop_scope(config: Config) -> Any:
    return config.getini("asyncio_default_test_loop_scope")


_RUNNER_TEARDOWN_WARNING = """\
An exception occurred during teardown of an asyncio.Runner. \
The reason is likely that you closed the underlying event loop in a test, \
which prevents the cleanup of asynchronous generators by the runner.
This warning will become an error in future versions of pytest-asyncio. \
Please ensure that your tests don't close the event loop. \
Here is the traceback of the exception triggered during teardown:
%s
"""


def _create_scoped_runner_fixture(scope: _ScopeName) -> Callable:
    @pytest.fixture(
        scope=scope,
        name=f"_{scope}_scoped_runner",
    )
    def _scoped_runner(
        _asyncio_loop_factory,
        request: FixtureRequest,
    ) -> Iterator[Runner]:
        debug_mode = _get_asyncio_debug(request.config)
        warn_on_pending_tasks = _get_warn_on_pending_tasks(request.config)
        with _restore_event_loop_policy():
            runner = Runner(
                debug=debug_mode,
                loop_factory=_asyncio_loop_factory,
            ).__enter__()
            tracker: _PendingTaskTracker | None = None
            if warn_on_pending_tasks:
                tracker = _PendingTaskTracker(runner, scope)
                tracker.install()
                _RUNNER_TASK_TRACKERS[runner] = tracker
            if _asyncio_loop_factory is not None:
                _set_event_loop(runner.get_loop())
            pending_warnings: list[str] = []
            try:
                yield runner
            except Exception as e:
                runner.__exit__(type(e), e, e.__traceback__)
            else:
                if tracker is not None:
                    pending_warnings = tracker.collect_remaining_warnings()
                with warnings.catch_warnings():
                    warnings.filterwarnings(
                        "ignore", ".*BaseEventLoop.shutdown_asyncgens.*", RuntimeWarning
                    )
                    try:
                        runner.__exit__(None, None, None)
                    except RuntimeError:
                        warnings.warn(
                            _RUNNER_TEARDOWN_WARNING % traceback.format_exc(),
                            RuntimeWarning,
                        )
            finally:
                if _asyncio_loop_factory is not None:
                    _set_event_loop(None)
            for message in pending_warnings:
                warnings.warn(message, PendingTaskWarning)

    return _scoped_runner


for scope in Scope:
    globals()[f"_{scope.value}_scoped_runner"] = _create_scoped_runner_fixture(
        scope.value
    )


@pytest.fixture(scope="session")
def _asyncio_loop_factory(request: FixtureRequest) -> LoopFactory | None:
    return getattr(request, "param", None)


def is_async_test(item: Item) -> bool:
    """Returns whether a test item is a pytest-asyncio test"""
    return isinstance(item, PytestAsyncioFunction)


def _unused_port(socket_type: int) -> int:
    """Find an unused localhost port from 1024-65535 and return it."""
    with contextlib.closing(socket.socket(type=socket_type)) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def unused_tcp_port() -> int:
    return _unused_port(socket.SOCK_STREAM)


@pytest.fixture
def unused_udp_port() -> int:
    return _unused_port(socket.SOCK_DGRAM)


@pytest.fixture(scope="session")
def unused_tcp_port_factory() -> Callable[[], int]:
    """A factory function, producing different unused TCP ports."""
    produced = set()

    def factory():
        """Return an unused port."""
        port = _unused_port(socket.SOCK_STREAM)

        while port in produced:
            port = _unused_port(socket.SOCK_STREAM)

        produced.add(port)

        return port

    return factory


@pytest.fixture(scope="session")
def unused_udp_port_factory() -> Callable[[], int]:
    """A factory function, producing different unused UDP ports."""
    produced = set()

    def factory():
        """Return an unused port."""
        port = _unused_port(socket.SOCK_DGRAM)

        while port in produced:
            port = _unused_port(socket.SOCK_DGRAM)

        produced.add(port)

        return port

    return factory
