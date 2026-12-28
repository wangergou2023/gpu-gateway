"""Lease readiness when VRAM is already held without a lease holder."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lease import LeaseManager


def make_runtime(*, ready, usage, release_ok=True):
    logs: list[tuple[str, str, str]] = []
    rt = SimpleNamespace(
        ensure_online=AsyncMock(return_value=True),
        vram_ready=AsyncMock(side_effect=ready),
        service_ids=lambda: ["comfyui", "strata"],
        vram_by_service=lambda: usage,
        release_service=AsyncMock(return_value={"ok": release_ok}),
        on_busy_policy=lambda sid: "wait",
    )

    def log(level, service, message, **kwargs):
        logs.append((level, service, message))

    rt.log = log
    return rt, logs


class LeaseAdoptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_target_already_holding_vram_can_be_granted(self):
        rt, _ = make_runtime(
            ready=[False],
            usage={"strata": 17000, "comfyui": 100},
        )
        lease = LeaseManager(rt)
        self.assertTrue(await lease._ready("strata"))
        rt.release_service.assert_not_awaited()

    async def test_stale_other_service_is_released_before_granting_target(self):
        rt, _ = make_runtime(
            ready=[False, True],
            usage={"strata": 17000, "comfyui": 100},
        )
        lease = LeaseManager(rt)
        self.assertTrue(await lease._ready("comfyui"))
        rt.release_service.assert_awaited_once_with("strata", force=False)

    async def test_release_failure_blocks_grant(self):
        rt, _ = make_runtime(
            ready=[False],
            usage={"strata": 17000, "comfyui": 100},
            release_ok=False,
        )
        lease = LeaseManager(rt)
        self.assertFalse(await lease._ready("comfyui"))


if __name__ == "__main__":
    unittest.main()
