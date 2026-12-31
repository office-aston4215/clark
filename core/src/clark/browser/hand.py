"""How a person's hand moves and hesitates: the pointer's path to an element, the pauses before a click or key."""

import asyncio
import math
import random
from collections.abc import Awaitable

from playwright.async_api import Locator, Page, Position


def curve(start: tuple[float, float], end: tuple[float, float]) -> list[tuple[float, float]]:
    """The points a hand moves the pointer through from `start` to `end`: a bent path, slow at both ends."""
    (x0, y0), (x3, y3) = start, end
    dx, dy = x3 - x0, y3 - y0
    distance = math.hypot(dx, dy)
    if distance < 1:
        return [end]
    nx, ny = -dy / distance, dx / distance  # across the straight line
    bend = random.uniform(-0.25, 0.25) * distance
    (x1, y1), (x2, y2) = (
        (x0 + dx * f + nx * bend * g, y0 + dy * f + ny * bend * g) for f, g in ((0.3, 1), (0.7, random.uniform(0.3, 1)))
    )
    steps, points = max(8, min(40, int(distance / 25))), []
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)  # ease in and out
        u = 1 - t
        points.append(
            (
                u**3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3,
                u**3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3,
            )
        )
    return points


def pause(low: float = 0.12, high: float = 0.45) -> Awaitable:
    """A person's moment before they act."""
    return asyncio.sleep(random.uniform(low, high))


class Hand:
    """An Agent's pointer: where it is, over whichever of its tabs."""

    def __init__(self):
        self.at = random.uniform(300, 900), random.uniform(200, 600)

    async def glide(self, page: Page, target: Locator) -> Position | None:
        """The pointer moves to a point inside the element along a `curve`; that point, for the click. Playwright's own
        click then checks the element and presses there. An element with no box is left to Playwright."""
        await pause()
        await target.scroll_into_view_if_needed()
        box = await target.bounding_box()
        if box is None:
            return None
        at: Position = {"x": box["width"] * random.uniform(0.3, 0.7), "y": box["height"] * random.uniform(0.3, 0.7)}
        end = (box["x"] + at["x"], box["y"] + at["y"])
        for x, y in curve(self.at, end):
            await page.mouse.move(x, y)
            await asyncio.sleep(random.uniform(0.006, 0.016))
        self.at = end
        await pause(0.05, 0.15)
        return at
