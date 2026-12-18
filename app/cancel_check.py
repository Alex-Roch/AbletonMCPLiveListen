"""Intentionally cancel an owned real-time take in the disposable study."""

import anyio
from checks import fixture
from bridge import stable
from listening import require


async def cancel(b):
    fixture(b)
    before = b.state()
    with anyio.move_on_after(2.7) as scope:
        await b.capture(1, 4, 0)
    require(scope.cancel_called and b.temp, "Did not exercise cancellation")
    after = b.state()
    require(
        stable(before) == stable(after), "Capture cancellation left a state difference"
    )
    return "Cancelled and restored", len(after["tracks"]), after["song"]
