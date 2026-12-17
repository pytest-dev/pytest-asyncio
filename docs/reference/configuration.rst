=============
Configuration
=============

.. _configuration/asyncio_default_fixture_loop_scope:

asyncio_default_fixture_loop_scope
==================================
Determines the default event loop scope of asynchronous fixtures. When this configuration option is unset, it defaults to the fixture scope. In future versions of pytest-asyncio, the value will default to ``function`` when unset. Possible values are: ``function``, ``class``, ``module``, ``package``, ``session``, ``fixture-scope``. Setting the value to ``fixture-scope`` makes each asynchronous fixture use an event loop whose scope matches that fixture's scope.

.. _configuration/asyncio_default_test_loop_scope:

asyncio_default_test_loop_scope
===============================
Determines the default event loop scope of asynchronous tests. When this configuration option is unset, it defaults to function scope. Possible values are: ``function``, ``class``, ``module``, ``package``, ``session``

.. _configuration/asyncio_debug:

asyncio_debug
=============
Enables `asyncio debug mode <https://docs.python.org/3/library/asyncio-dev.html#debug-mode>`_ for the default event loop used by asynchronous tests and fixtures.

The debug mode can be set by the ``asyncio_debug`` configuration option in the `configuration file
<https://docs.pytest.org/en/latest/reference/customize.html>`_:

.. code-block:: ini

   # pytest.ini
   [pytest]
   asyncio_debug = true

The value can also be set via the ``--asyncio-debug`` command-line option:

.. code-block:: bash

   $ pytest tests --asyncio-debug

By default, asyncio debug mode is disabled.

.. _configuration/asyncio_warn_on_pending_tasks:

asyncio_warn_on_pending_tasks
=============================
Emits a ``pytest_asyncio.PendingTaskWarning`` (a subclass of ``RuntimeWarning``) if any asyncio tasks remain unfinished when a test, fixture, or event loop scope finishes tearing down.

Pending task warnings can be enabled via the ``asyncio_warn_on_pending_tasks`` configuration option in the `configuration file
<https://docs.pytest.org/en/latest/reference/customize.html>`_:

.. code-block:: ini

   # pytest.ini
   [pytest]
   asyncio_warn_on_pending_tasks = true

The value can also be enabled via the ``--asyncio-warn-on-pending-tasks`` command-line option:

.. code-block:: bash

   $ pytest tests --asyncio-warn-on-pending-tasks

To treat pending tasks as test errors, promote ``pytest_asyncio.PendingTaskWarning`` using pytest's standard warning filters:

.. code-block:: toml

   [tool.pytest.ini_options]
   asyncio_warn_on_pending_tasks = true
   filterwarnings = [
       "error::pytest_asyncio.PendingTaskWarning",
   ]

By default, pending task warnings are disabled.

asyncio_mode
============
The pytest-asyncio mode can be set by the ``asyncio_mode`` configuration option in the `configuration file
<https://docs.pytest.org/en/latest/reference/customize.html>`_:

.. code-block:: ini

   # pytest.ini
   [pytest]
   asyncio_mode = auto

The value can also be set via the ``--asyncio-mode`` command-line option:

.. code-block:: bash

   $ pytest tests --asyncio-mode=strict


If the asyncio mode is set in both the pytest configuration file and the command-line option, the command-line option takes precedence. If no asyncio mode is specified, the mode defaults to `strict`.
