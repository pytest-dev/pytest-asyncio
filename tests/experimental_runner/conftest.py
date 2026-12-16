from __future__ import annotations

import pytest


@pytest.fixture
def pytester(pytester: pytest.Pytester) -> pytest.Pytester:
    """Use the experimental runner regardless of the outer session's runner."""
    pytester.makeini("""
        [pytest]
        asyncio_mode = strict
        asyncio_experimental_runner = true
        asyncio_default_fixture_loop_scope = function
    """)
    return pytester
