"""GPU telemetry failures must never count as successful VRAM verification.

Run: python -m unittest discover -s backend/tests
"""
import copy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import DEFAULT_CONFIG
from app.runtime import Runtime


class GpuSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.runtime = Runtime(SimpleNamespace(data=copy.deepcopy(DEFAULT_CONFIG)))

    async def test_missing_sampler_cannot_reuse_old_idle_sample(self):
        self.runtime.gpus = [{"usedMiB": 0}]
        with patch("app.runtime.gpu.sample", new=AsyncMock(side_effect=RuntimeError("missing nvidia-smi"))):
            self.assertFalse(await self.runtime.vram_ready())
            self.assertFalse(await self.runtime._wait_vram(0.01))
        self.assertEqual(self.runtime.gpus, [])

    async def test_empty_gpu_selection_is_not_ready(self):
        with patch("app.runtime.gpu.sample", new=AsyncMock(return_value=[])):
            self.assertFalse(await self.runtime.vram_ready())

    async def test_fresh_idle_sample_recovers_after_failure(self):
        sampler = AsyncMock(side_effect=[ValueError("malformed sample"), [{"usedMiB": 0}], [{"usedMiB": 0}]])
        with patch("app.runtime.gpu.sample", new=sampler):
            self.assertTrue(await self.runtime.vram_ready())
        self.assertIsNone(self.runtime._gpu_error)


if __name__ == "__main__":
    unittest.main()
