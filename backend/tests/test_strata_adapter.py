"""Strata adapter: auth, status polling, unload and busy detection.

Run: python -m unittest discover -s backend/tests
"""
import copy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.clients import BackendClient, BackendError
from app.config import DEFAULT_CONFIG
from app.proxy import is_heavy
from app.runtime import Runtime


class StrataProxyTests(unittest.TestCase):
    def test_inference_routes_are_heavy(self):
        service = {"adapter": "strata"}
        for path in (
            "/completion",
            "/v1/chat/completions",
            "/v1/completions",
            "/v1/messages",
            "/v1/responses",
            "/v1/images/generations",
        ):
            self.assertTrue(is_heavy(service, "POST", path), path)

    def test_management_and_read_routes_are_light(self):
        service = {"adapter": "strata"}
        self.assertFalse(is_heavy(service, "GET", "/v1/status"))
        self.assertFalse(is_heavy(service, "GET", "/v1/models"))
        self.assertFalse(is_heavy(service, "GET", "/health"))
        self.assertFalse(is_heavy(service, "POST", "/unload"))
        self.assertFalse(is_heavy(service, "POST", "/v1/messages/count_tokens"))
        self.assertFalse(is_heavy(service, "GET", "/v1/chat/completions"))


class StrataClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api_key = "test-secret"
        self.requests: list[dict] = []

        async def status(request: web.Request) -> web.Response:
            self.requests.append(
                {
                    "path": request.path,
                    "auth": request.headers.get("Authorization"),
                }
            )
            if request.headers.get("Authorization") != f"Bearer {self.api_key}":
                return web.json_response({"error": "missing or wrong API key"}, status=401)
            return web.json_response(
                {
                    "service": "strata",
                    "model": "qwen4-test",
                    "loaded": True,
                    "engine": "0.1.94",
                    "activity": {"requests": 3, "in_flight": 2},
                }
            )

        async def unload(request: web.Request) -> web.Response:
            raw = await request.read()
            self.requests.append(
                {
                    "path": request.path,
                    "query": request.query_string,
                    "content_type": request.content_type,
                    "auth": request.headers.get("Authorization"),
                    "body": raw.decode(),
                }
            )
            if request.headers.get("Authorization") != f"Bearer {self.api_key}":
                return web.json_response({"error": "missing or wrong API key"}, status=401)
            if request.content_type != "application/json":
                return web.json_response({"error": "send application/json"}, status=415)
            return web.json_response({"status": "unloaded"})

        app = web.Application()
        app.router.add_get("/v1/status", status)
        app.router.add_post("/unload", unload)
        self.server = TestServer(app)
        await self.server.start_server()
        self.session = aiohttp.ClientSession()
        self.client = BackendClient(self.session)
        self.service = {
            "id": "strata",
            "adapter": "strata",
            "backend": str(self.server.make_url("")).rstrip("/"),
            "strata": {"apiKey": self.api_key},
            "release": {"timeoutSec": 30},
        }

    async def asyncTearDown(self):
        await self.session.close()
        await self.server.close()

    async def test_status_sends_bearer_and_parses_inflight(self):
        info = await self.client.strata_status(self.service)
        self.assertEqual(
            info,
            {
                "loaded": True,
                "model": "qwen4-test",
                "engine": "0.1.94",
                "inFlight": 2,
                "pending": 0,
            },
        )
        self.assertEqual(self.requests[-1]["auth"], f"Bearer {self.api_key}")

    async def test_wrong_key_reports_and_does_not_swallow_401(self):
        self.service["strata"]["apiKey"] = "wrong"
        with self.assertRaises(BackendError) as ctx:
            await self.client.strata_status(self.service)
        self.assertIn("401", str(ctx.exception))

    async def test_unload_posts_json_with_wait(self):
        result = await self.client.unload_strata(self.service, wait_s=5.0)
        self.assertEqual(result, "unloaded")
        sent = self.requests[-1]
        self.assertEqual(sent["path"], "/unload")
        self.assertEqual(sent["query"], "wait=5")
        self.assertEqual(sent["content_type"], "application/json")
        self.assertEqual(sent["body"], "{}")
        self.assertEqual(sent["auth"], f"Bearer {self.api_key}")


class StrataRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        store = SimpleNamespace(data=copy.deepcopy(DEFAULT_CONFIG))
        store.service = lambda sid: next(
            (s for s in store.data["services"] if s["id"] == sid), None
        )
        store.idle_seconds = lambda sid: float(store.data["lease"]["idleReleaseSec"])
        self.runtime = Runtime(store)
        self.service = self.runtime.store.service("strata")

    def test_default_config_includes_strata(self):
        self.assertIsNotNone(self.service)
        self.assertEqual(self.service["adapter"], "strata")
        self.assertEqual(self.service["health"]["path"], "/health")

    def test_busy_uses_inflight_from_strata_status(self):
        self.assertFalse(self.runtime.is_busy("strata"))
        self.runtime.strata["strata"] = {"inFlight": 1, "pending": 0}
        self.assertTrue(self.runtime.is_busy("strata"))
        self.runtime.strata["strata"] = {"inFlight": 0, "pending": 0}
        self.assertFalse(self.runtime.is_busy("strata"))

    async def test_release_calls_strata_unload_and_verifies_vram(self):
        self.runtime.client = SimpleNamespace(
            unload_strata=AsyncMock(return_value="unloaded"),
        )
        sample = [{"usedMiB": 0}]
        with patch(
            "app.runtime.gpu.sample", new=AsyncMock(return_value=sample)
        ):
            result = await self.runtime.release_service("strata")
        self.assertTrue(result["ok"])
        self.runtime.client.unload_strata.assert_awaited_once_with(
            self.service, wait_s=5.0
        )


if __name__ == "__main__":
    unittest.main()
