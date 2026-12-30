"""Count actual SDK send attempts without contacting a provider."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import openai
from tenacity import RetryError

from radar.utils.llm import AsyncLLMEngine

try:
    import httpx2 as httpx
except ImportError:
    import httpx


class RetryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = AsyncLLMEngine(
            "mock", api_key="offline", base_url="https://example.invalid/v1"
        )
        self.addAsyncCleanup(self.engine.client.close)

    async def generate(self, status, recover=False, headers=None):
        self.sends = 0

        async def send(request, **kwargs):
            self.sends += 1
            if recover and self.sends == 2:
                return httpx.Response(
                    200,
                    request=request,
                    json={
                        "choices": [{"message": {"role": "assistant", "content": "ok"}}]
                    },
                )
            if status is None:
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(
                status,
                request=request,
                headers=headers,
                json={"error": {"message": "test"}},
            )

        with patch.object(self.engine.client._client, "send", send), patch(
            "asyncio.sleep", new=AsyncMock()
        ):
            return await self.engine._generate_single("system", "test")

    async def test_permanent_errors_fail_immediately(self):
        for status in (400, 401, 403, 404, 422):
            with self.subTest(status=status):
                with self.assertRaises(openai.APIStatusError) as error:
                    await self.generate(status)
                self.assertEqual(error.exception.status_code, status)
                self.assertEqual(self.sends, 1)

    async def test_transient_errors_share_one_budget(self):
        for status in (408, 409, 429, 500, 503):
            with self.subTest(status=status):
                with self.assertRaises(RetryError):
                    await self.generate(status)
                self.assertEqual(self.sends, 8)

    async def test_recovers_after_temporary_failure(self):
        self.assertEqual(await self.generate(503, recover=True), "ok")
        self.assertEqual(self.sends, 2)

    async def test_timeout_can_recover(self):
        self.assertEqual(await self.generate(None, recover=True), "ok")
        self.assertEqual(self.sends, 2)

    async def test_server_can_disable_retries(self):
        with self.assertRaises(openai.APIStatusError):
            await self.generate(503, headers={"x-should-retry": "false"})
        self.assertEqual(self.sends, 1)
