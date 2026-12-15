"""D2 task evaluation in the normal test run (a short sample; CI's services-ci step runs the full 60)."""

from __future__ import annotations

import pytest
from task_eval import SCENARIOS, evaluate

pytestmark = pytest.mark.anyio


async def test_every_scenario_succeeds_on_a_short_sample() -> None:
    report = await evaluate(runs=2 * len(SCENARIOS), seed=7)
    assert report["failures"] == []
    assert set(report["by_scenario"]) == set(SCENARIOS)
