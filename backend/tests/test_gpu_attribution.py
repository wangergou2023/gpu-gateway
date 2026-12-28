"""Windows WDDM VRAM attribution via GPU Process Memory counters.

Run: python -m unittest discover -s backend/tests
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import gpu

MIB = 1024 * 1024


class GpuAttributionTests(unittest.TestCase):
    def test_windows_counters_attribute_services_and_dedupe_pids(self):
        gpu_rows = (
            "0, GPU-0, RTX 4060 Ti, 16380, 10000\n"
            "1, GPU-1, RTX 3060, 12288, 4000\n"
        )
        app_rows = (
            "GPU-0, 100, [N/A]\n"
            "GPU-0, 200, [N/A]\n"
            "GPU-1, 100, [N/A]\n"
        )

        def fake_run(args):
            if "--query-gpu=index,uuid,name,memory.total,memory.used" in args:
                return gpu_rows
            if "--query-compute-apps=gpu_uuid,pid,used_memory" in args:
                return app_rows
            raise AssertionError(args)

        process_mem = {
            100: {"luid0": 6000 * MIB, "luid1": 3000 * MIB},
            200: {"luid0": 1000 * MIB},
        }
        adapter_mem = {"luid0": 9000 * MIB, "luid1": 3900 * MIB}

        def classify(pid: int) -> str:
            return "strata" if pid == 100 else "comfyui"

        with patch.object(gpu, "IS_WIN", True), patch.object(
            gpu, "_run", side_effect=fake_run
        ), patch.object(
            gpu, "_windows_gpu_counters", return_value=(process_mem, adapter_mem)
        ), patch.object(
            gpu, "_classify", side_effect=classify
        ):
            result = gpu._sample_sync([])

        self.assertEqual(len(result), 2)
        gpu0, gpu1 = result
        self.assertEqual(gpu0["byService"], {"strata": 6000, "comfyui": 1000})
        self.assertEqual(gpu0["systemMiB"], 3000)
        self.assertEqual(gpu1["byService"], {"strata": 3000})
        self.assertEqual(gpu1["systemMiB"], 1000)

    def test_service_memory_is_scaled_when_counter_slightly_exceeds_total(self):
        gpu_rows = "0, GPU-0, RTX 4060 Ti, 16380, 5000\n"
        app_rows = "GPU-0, 100, [N/A]\n"

        def fake_run(args):
            if "--query-gpu=index,uuid,name,memory.total,memory.used" in args:
                return gpu_rows
            if "--query-compute-apps=gpu_uuid,pid,used_memory" in args:
                return app_rows
            raise AssertionError(args)

        process_mem = {100: {"luid0": 5200 * MIB}}
        adapter_mem = {"luid0": 5000 * MIB}
        with patch.object(gpu, "IS_WIN", True), patch.object(
            gpu, "_run", side_effect=fake_run
        ), patch.object(
            gpu, "_windows_gpu_counters", return_value=(process_mem, adapter_mem)
        ), patch.object(
            gpu, "_classify", return_value="strata"
        ):
            result = gpu._sample_sync([])

        gpu0 = result[0]
        self.assertEqual(gpu0["byService"], {"strata": 5000})
        self.assertEqual(gpu0["systemMiB"], 0)


if __name__ == "__main__":
    unittest.main()
