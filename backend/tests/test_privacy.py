import base64
import hashlib
import io
import unittest
from contextlib import redirect_stdout, redirect_stderr
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cryptography.fernet import Fernet
from fastapi import HTTPException
from starlette.requests import Request

from app.config import settings
from app.models import LoginRequest, User
from app.routers import users
from app.services import passwords, sms_service
from database.migrate_passwords import migrate_users


def legacy_password(password, key):
    key_bytes = base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest())
    return Fernet(key_bytes).encrypt(password.encode()).decode()


class PasswordTests(unittest.TestCase):
    def test_salted_argon2_and_wrong_password(self):
        first = passwords.hash_password("test-password-123")
        second = passwords.hash_password("test-password-123")
        self.assertTrue(first.startswith("$argon2id$"))
        self.assertNotEqual(first, second)
        self.assertTrue(passwords.verify_password("test-password-123", first))
        self.assertFalse(passwords.verify_password("wrong", first))
        self.assertFalse(passwords.needs_rehash(first))

    def test_legacy_verification_and_conversion(self):
        plain = "test-password-123"
        sha = hashlib.sha256(plain.encode()).hexdigest()
        self.assertTrue(passwords.verify_password(plain, sha))
        self.assertFalse(passwords.verify_password("wrong", sha))
        with patch.object(settings, "password_encryption_key", "test-only-legacy-key"):
            old = legacy_password(plain, settings.password_encryption_key)
            self.assertTrue(passwords.verify_password(plain, old))
            self.assertFalse(passwords.verify_password("wrong", old))
            self.assertTrue(passwords.needs_rehash(old))
            self.assertTrue(passwords.verify_password(plain, passwords.migrate_legacy_hash(old)))

    def test_invalid_credentials_fail_closed(self):
        for stored in (None, "", "not-a-hash", "$argon2id$invalid"):
            self.assertFalse(passwords.verify_password("test", stored))
        self.assertFalse(passwords.verify_password("", passwords.hash_password("test")))
        with self.assertRaises(ValueError):
            passwords.hash_password("")

    def test_api_model_never_serializes_passwords(self):
        document = dict(id="user", username="test", password_hash="hash", plain_password="secret", password="secret")
        response = User(**users.user_doc_to_api_dict(document)).model_dump()
        for key in ("password_hash", "plain_password", "password"):
            self.assertNotIn(key, response)
            self.assertNotIn(key, User.model_json_schema()["properties"])


class LoginPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_login_routes_upgrade_legacy_and_reject_bad_password(self):
        plain = "test-password-123"
        request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1000)})
        for route in (users.login, users.admin_login):
            user = dict(_id="object", id="user", username="private-user", is_admin=True,
                        password_hash=hashlib.sha256(plain.encode()).hexdigest(), plain_password="old-secret")
            collection = SimpleNamespace(find_one=AsyncMock(return_value=user), update_one=AsyncMock())
            database = SimpleNamespace(users=collection)
            with patch.object(users, "get_database", return_value=database), patch.object(users.db, "client", object()):
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(output):
                    result = await route(LoginRequest(username="private-user", password=plain), request)
                # unittest may emit asyncio slow-callback diagnostics while hashing.
                for sensitive in (plain, "private-user", "old-secret", user["password_hash"]):
                    self.assertNotIn(sensitive, output.getvalue())
                changes = collection.update_one.call_args.args
                self.assertEqual(changes[0]["password_hash"], user["password_hash"])
                self.assertTrue(passwords.verify_password(plain, changes[1]["$set"]["password_hash"]))
                self.assertNotIn("password_hash", result.user.model_dump())
                self.assertNotIn("plain_password", result.user.model_dump())
                collection.update_one.reset_mock()
                with self.assertRaises(HTTPException) as caught:
                    await route(LoginRequest(username="private-user", password="wrong"), request)
                self.assertEqual(caught.exception.status_code, 401)
                collection.update_one.assert_not_awaited()
        users.login_attempts.clear()

    async def test_current_hash_needs_no_database_write(self):
        collection = SimpleNamespace(update_one=AsyncMock())
        await users.upgrade_password_hash(collection, {"id": "user", "password_hash": passwords.hash_password("test")}, "test")
        collection.update_one.assert_not_awaited()


class SmsPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_failures_do_not_expose_response_or_credentials(self):
        provider = SimpleNamespace(send_sms=Mock(side_effect=RuntimeError("private-phone private-api-key 123456")))
        output = io.StringIO()
        with patch.object(settings, "sms_enabled", True), \
             patch("alibabacloud_dysmsapi20170525.client.Client", return_value=provider), \
             redirect_stdout(output), redirect_stderr(output):
            with self.assertRaises(RuntimeError) as caught:
                await sms_service.send_verification_sms("private-phone", "123456")
        self.assertEqual(output.getvalue(), "")
        for secret in ("private-phone", "private-api-key", "123456"):
            self.assertNotIn(secret, str(caught.exception))

    async def test_disabled_sms_is_silent_in_development_and_rejected_elsewhere(self):
        for send in (sms_service.send_verification_sms, sms_service.send_reset_password_sms):
            with patch.object(settings, "sms_enabled", False):
                output = io.StringIO()
                with patch.object(settings, "app_env", "dev"), redirect_stdout(output), redirect_stderr(output):
                    await send("test-recipient", "123456")
                self.assertEqual(output.getvalue(), "")
                for environment in ("prod", "test"):
                    with patch.object(settings, "app_env", environment):
                        with self.assertRaises(RuntimeError) as caught:
                            await send("test-recipient", "123456")
                        self.assertNotIn("123456", str(caught.exception))
                        self.assertNotIn("test-recipient", str(caught.exception))


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_does_not_write_and_apply_uses_compare_and_swap(self):
        with patch.object(settings, "password_encryption_key", "test-only-key"):
            old = legacy_password("test-password-123", settings.password_encryption_key)
            documents = [{"_id": "one", "password_hash": old},
                         {"_id": "two", "password_hash": hashlib.sha256(b"test").hexdigest()},
                         {"_id": "three", "password_hash": "invalid"}]

            class Collection:
                update_one = AsyncMock(return_value=SimpleNamespace(modified_count=1))
                update_many = AsyncMock()

                def find(self, *args):
                    async def cursor():
                        for document in documents:
                            yield document
                    return cursor()

            collection = Collection()
            preview = await migrate_users(collection)
            self.assertEqual(preview["sha256_requires_login"], 1)
            collection.update_one.assert_not_awaited()
            collection.update_many.assert_not_awaited()
            result = await migrate_users(collection, apply=True)
            self.assertEqual(result["migrated"], 1)
            self.assertEqual(result["invalid"], 1)
            query, update = collection.update_one.call_args.args
            self.assertEqual(query, {"_id": "one", "password_hash": old})
            self.assertTrue(passwords.verify_password("test-password-123", update["$set"]["password_hash"]))
            collection.update_many.assert_awaited_once()
