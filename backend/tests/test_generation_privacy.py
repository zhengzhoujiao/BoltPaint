import io
import logging
import unittest
from contextlib import contextmanager, redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException

from app.config import settings
from app.models import ArtworkCreate, ComicCreateRequest, TaskStatus
from app.routers import expansion, generate
from app.services.privacy import ProviderError, report_failure


PRIVATE = "private-content-sentinel"
API_KEY = "test-only-provider-credential"
USER_ID = "private-account-sentinel"


@contextmanager
def provider(handler):
    original_client = httpx.AsyncClient
    with patch("httpx.AsyncClient", side_effect=lambda *a, **kw: original_client(transport=httpx.MockTransport(handler))):
        yield


def database():
    return SimpleNamespace(
        users=SimpleNamespace(find_one=AsyncMock(return_value={"balance_beans": 100}), update_one=AsyncMock()),
        pricing_strategies=SimpleNamespace(find_one=AsyncMock(return_value={"price_1k": 5})),
        tasks=SimpleNamespace(update_one=AsyncMock(), find_one=AsyncMock(return_value={"comic_data": {"pages": [{}]}})),
    )


class FailureDiagnosticTests(unittest.TestCase):
    def test_diagnostics_never_format_exception_or_traceback(self):
        class UnprintableError(Exception):
            def __str__(self):
                raise AssertionError("exception text must not be inspected")

        logger = logging.getLogger("privacy-test")
        request = httpx.Request("GET", "https://example.com/?key=" + API_KEY)
        errors = [UnprintableError(PRIVATE), httpx.ReadTimeout(PRIVATE, request=request),
                  httpx.ConnectError(PRIVATE, request=request), ProviderError(429),
                  httpx.HTTPStatusError(PRIVATE, request=request, response=httpx.Response(503, request=request))]
        for error in errors:
            with self.subTest(kind=type(error).__name__), self.assertLogs(logger) as captured:
                message = report_failure(logger, "test_operation", error)
            output = "\n".join(captured.output)
            reference = message.split("：")[-1].rstrip("）")
            self.assertEqual(len(reference), 16)
            self.assertIn(reference, output)
            for secret in (PRIVATE, API_KEY):
                self.assertNotIn(secret, message + output)
            self.assertTrue(all(record.exc_info is None for record in captured.records))


class GenerationPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_expansion_success_keeps_content_in_request_and_key_in_header(self):
        db = database()
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"inlineData": {"data": "aW1hZ2U="}}]}}]})

        stdout = io.StringIO()
        with provider(handler), patch.object(expansion, "get_database", return_value=db), \
             patch.object(expansion, "get_dynamic_setting", new=AsyncMock(side_effect=[False, API_KEY])), \
             patch.object(expansion, "save_expansion_image", new=AsyncMock(return_value="/generated/test.png")), \
             self.assertLogs(expansion.logger, level="INFO") as captured, redirect_stdout(stdout):
            result = await expansion.generate_expansion(expansion.ExpansionRequest(
                base64_image="data:image/png;base64,aW1hZ2U=", prompt=PRIVATE, aspect_ratio="1:1"), USER_ID)
        self.assertEqual(result.image_url, "/generated/test.png")
        self.assertEqual(result.cost, 5)
        self.assertEqual(seen[0].headers["x-goog-api-key"], API_KEY)
        self.assertNotIn(API_KEY, str(seen[0].url))
        self.assertIn(PRIVATE, seen[0].content.decode())
        db.users.update_one.assert_awaited_once()
        for secret in (PRIVATE, API_KEY, USER_ID):
            self.assertNotIn(secret, "\n".join(captured.output) + stdout.getvalue())

    async def test_expansion_failure_does_not_echo_provider_body_and_refunds(self):
        db = database()
        for transport_error in (False, True):
            def handler(request):
                if transport_error:
                    raise httpx.ReadTimeout(PRIVATE + API_KEY, request=request)
                return httpx.Response(400, text=PRIVATE + API_KEY)

            db.users.update_one.reset_mock()
            stdout = io.StringIO()
            with provider(handler), patch.object(expansion, "get_database", return_value=db), \
                 patch.object(expansion, "get_dynamic_setting", new=AsyncMock(side_effect=[False, API_KEY])), \
                 self.assertLogs(expansion.logger) as captured, redirect_stdout(stdout):
                with self.assertRaises(HTTPException) as caught:
                    await expansion.generate_expansion(expansion.ExpansionRequest(
                        base64_image="aW1hZ2U=", prompt=PRIVATE, aspect_ratio="1:1"), USER_ID)
            self.assertEqual(caught.exception.status_code, 500)
            self.assertEqual(db.users.update_one.await_count, 2)
            self.assertEqual(db.users.update_one.call_args.args[1]["$inc"]["balance_beans"], 5)
            output = caught.exception.detail + "\n".join(captured.output) + stdout.getvalue()
            for secret in (PRIVATE, API_KEY, USER_ID):
                self.assertNotIn(secret, output)

    async def test_background_generation_sanitizes_stored_error_and_refunds(self):
        db = database()
        request = ArtworkCreate(user_input_prompt=PRIVATE, system_instruction=PRIVATE, aspect_ratio="1:1")
        with patch.object(generate, "get_database", return_value=db), \
             patch.object(generate, "_process_evolink_generation_task", new=AsyncMock(side_effect=RuntimeError(PRIVATE + API_KEY))), \
             self.assertLogs(generate.logger) as captured:
            await generate.process_generation_task("task-test", request, None, {}, USER_ID, 10, [])
        updates = [call.args[1]["$set"] for call in db.tasks.update_one.call_args_list]
        failure = next(update for update in updates if update.get("status") == TaskStatus.FAILED)
        output = failure["error_message"] + "\n".join(captured.output)
        for secret in (PRIVATE, API_KEY, USER_ID):
            self.assertNotIn(secret, output)
        self.assertIn("错误编号", failure["error_message"])
        db.users.update_one.assert_awaited_once()
        self.assertEqual(db.users.update_one.call_args.args[1]["$inc"]["balance_beans"], 10)

    async def test_evolink_rejects_raw_error_bodies_and_unexpected_response(self):
        for status, body in [(401, {"error": {"message": PRIVATE}}), (200, {"unexpected": PRIVATE})]:
            with provider(lambda request: httpx.Response(status, json=body)):
                with self.assertRaises(Exception) as caught:
                    await generate._create_evolink_image_task("model", PRIVATE, "1:1", API_KEY)
            self.assertNotIn(PRIVATE, str(caught.exception))

    async def test_failure_record_and_refund_errors_do_not_escape_background_tasks(self):
        db = database()
        db.tasks.update_one.side_effect = RuntimeError(PRIVATE)
        db.tasks.find_one.side_effect = RuntimeError(PRIVATE)
        db.users.update_one.side_effect = RuntimeError(PRIVATE)
        image = ArtworkCreate(user_input_prompt=PRIVATE, aspect_ratio="1:1")
        comic = ComicCreateRequest(comic_title=PRIVATE, characters=PRIVATE, plot=PRIVATE, pages=1)
        with patch.object(generate, "get_database", return_value=db), \
             patch.object(generate, "get_dynamic_setting", new=AsyncMock(side_effect=RuntimeError(PRIVATE))), \
             self.assertLogs(generate.logger) as captured:
            await generate.process_generation_task("task", image, None, {}, USER_ID, 10, [])
            await generate.process_comic_generation_task("task", comic, USER_ID, 10)
            await generate.process_comic_page_redraw("task", USER_ID, 0, 1, PRIVATE, False, "1:1", 10)
        self.assertEqual(db.users.update_one.await_count, 3)
        self.assertNotIn(PRIVATE, "\n".join(captured.output))

    async def test_evolink_poll_never_logs_error_bodies(self):
        replies = iter([httpx.Response(500, text=PRIVATE), httpx.Response(200, json={"status": "failed", "error": {"message": PRIVATE}})])
        with provider(lambda request: next(replies)), patch.object(generate, "update_task_progress", new=AsyncMock()), \
             patch.object(generate.asyncio, "sleep", new=AsyncMock()), self.assertLogs(generate.logger) as captured:
            with self.assertRaises(Exception) as caught:
                await generate._poll_evolink_task("task", API_KEY, "local-task", poll_interval=1, max_wait=3)
        self.assertNotIn(PRIVATE, str(caught.exception) + "\n".join(captured.output))

    async def test_prompt_polish_provider_error_does_not_charge_or_expose_body(self):
        db = database()
        db.users.find_one_and_update = AsyncMock()
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(403, text=PRIVATE)
        with provider(handler), patch.object(generate, "get_database", return_value=db), \
             patch.object(settings, "nano_banana_api_key", API_KEY), self.assertLogs(generate.logger) as captured:
            with self.assertRaises(HTTPException) as caught:
                await generate.polish_prompt(PRIVATE, USER_ID)
        self.assertEqual(caught.exception.status_code, 502)
        self.assertEqual(seen[0].headers["x-goog-api-key"], API_KEY)
        self.assertNotIn(API_KEY, str(seen[0].url))
        self.assertNotIn(PRIVATE, caught.exception.detail + "\n".join(captured.output))
        db.users.find_one_and_update.assert_not_awaited()

    async def test_prompt_polish_accepts_json_body_and_rejects_query_only_requests(self):
        app = FastAPI()
        app.include_router(generate.router)
        app.dependency_overrides[generate.get_current_user_id] = lambda: USER_ID
        db = database()
        db.users.find_one_and_update = AsyncMock(return_value={"balance_beans": 99})
        original_client = httpx.AsyncClient
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "polished"}]}}]})
        async with original_client(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            with provider(handler), patch.object(generate, "get_database", return_value=db), \
                 patch.object(settings, "nano_banana_api_key", API_KEY):
                response = await client.post("/generate/polish-prompt", json={"prompt": PRIVATE})
                legacy = await client.post("/generate/polish-prompt", params={"prompt": PRIVATE})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"polished_prompt": "polished", "balance_beans": 99})
        self.assertEqual(legacy.status_code, 422)
        self.assertEqual(len(seen), 1)
        self.assertIn(PRIVATE, seen[0].content.decode())
        self.assertNotIn(PRIVATE, str(seen[0].url))
        db.users.find_one_and_update.assert_awaited_once()

    async def test_comic_invalid_script_never_logs_response_and_refunds(self):
        db = database()
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": PRIVATE}]}}]})
        request = ComicCreateRequest(comic_title=PRIVATE, characters=PRIVATE, plot=PRIVATE, pages=1)
        stdout = io.StringIO()
        with provider(handler), patch.object(generate, "get_database", return_value=db), \
             patch.object(generate, "get_dynamic_setting", new=AsyncMock(return_value=API_KEY)), \
             patch.object(generate.asyncio, "sleep", new=AsyncMock()), \
             self.assertLogs(generate.logger) as captured, redirect_stdout(stdout):
            await generate.process_comic_generation_task("task-test", request, USER_ID, 10)
        self.assertEqual(len(seen), 3)
        for sent in seen:
            self.assertEqual(sent.headers["x-goog-api-key"], API_KEY)
            self.assertNotIn(API_KEY, str(sent.url))
        failure = db.tasks.update_one.call_args.args[1]["$set"]
        self.assertEqual(failure["status"], TaskStatus.FAILED)
        output = failure["error_message"] + stdout.getvalue() + "\n".join(captured.output)
        for secret in (PRIVATE, API_KEY, USER_ID):
            self.assertNotIn(secret, output)
        db.users.update_one.assert_awaited_once()

    async def test_redraw_failure_sanitizes_page_error_and_refunds(self):
        db = database()
        with provider(lambda request: httpx.Response(500, text=PRIVATE)), \
             patch.object(generate, "get_database", return_value=db), \
             patch.object(generate, "get_dynamic_setting", new=AsyncMock(return_value=API_KEY)), \
             self.assertLogs(generate.logger) as captured:
            await generate.process_comic_page_redraw("task-test", USER_ID, 0, 1, PRIVATE, False, "1:1", 10)
        page = db.tasks.update_one.call_args.args[1]["$set"]["comic_data"]["pages"][0]
        self.assertFalse(page["is_redrawing"])
        for secret in (PRIVATE, API_KEY, USER_ID):
            self.assertNotIn(secret, page["redraw_error"] + "\n".join(captured.output))
        db.users.update_one.assert_awaited_once()


class RequestErrorPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_unhandled_request_returns_500_without_server_reraise(self):
        from app.main import app
        async def failing_route():
            raise RuntimeError(PRIVATE + API_KEY)
        original_routes = list(app.router.routes)
        app.add_api_route("/_privacy-test", failing_route)
        try:
            with self.assertLogs("app.main") as captured:
                # A raw re-raise would fail this request even after a 500 response.
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
                    response = await client.get("/_privacy-test")
            self.assertEqual(response.status_code, 500)
            self.assertIn("错误编号", response.json()["detail"])
            for secret in (PRIVATE, API_KEY):
                self.assertNotIn(secret, response.text + "\n".join(captured.output))
        finally:
            app.router.routes[:] = original_routes


if __name__ == "__main__":
    unittest.main()
