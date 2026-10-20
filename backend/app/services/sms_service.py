"""SMS delivery without logging phone numbers, codes, or provider responses."""
from app.config import settings


async def _send_sms(phone: str, code: str, template_code: str) -> None:
    if not settings.sms_enabled:
        if not settings.is_development:
            raise RuntimeError("短信服务未启用，请联系管理员")
        # No delivery in development. Do not write verification codes to logs.
        return

    try:
        from alibabacloud_dysmsapi20170525.client import Client
        from alibabacloud_dysmsapi20170525 import models as sms_models
        from alibabacloud_tea_openapi import models as open_api_models
        import json

        config = open_api_models.Config(
            access_key_id=settings.aliyun_access_key_id,
            access_key_secret=settings.aliyun_access_key_secret,
        )
        config.endpoint = "dysmsapi.aliyuncs.com"
        client = Client(config)
        request = sms_models.SendSmsRequest(
            phone_numbers=phone,
            sign_name=settings.aliyun_sms_sign_name,
            template_code=template_code,
            template_param=json.dumps({"code": code}),
        )
        response = client.send_sms(request)
        if response.body.code != "OK":
            raise RuntimeError("短信发送失败，请稍后重试")
    except Exception:
        # Provider exceptions can contain phone numbers, signed URLs and secrets.
        raise RuntimeError("短信发送失败，请检查短信服务配置后重试") from None


async def send_verification_sms(phone: str, code: str) -> None:
    await _send_sms(phone, code, settings.aliyun_sms_template_code)


async def send_reset_password_sms(phone: str, code: str) -> None:
    await _send_sms(phone, code, settings.aliyun_sms_reset_template_code)
