"""Diagnostics that never serialize requests, provider bodies or exceptions."""
import logging
import uuid

import httpx


class ProviderError(Exception):
    """Keep only an HTTP status, never the upstream response body or URL."""

    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__("Upstream request failed")


def report_failure(logger: logging.Logger, operation: str, error: Exception) -> str:
    """Return a public error reference and log only safe diagnostic fields.

    operation must be a constant event name supplied by application code.
    Do not add exception text, traceback, headers or request URLs here.
    """
    reference = uuid.uuid4().hex[:16]
    status = None
    if isinstance(error, httpx.TimeoutException):
        kind = "timeout"
        message = "服务请求超时，请稍后重试"
    elif isinstance(error, (ProviderError, httpx.HTTPStatusError)):
        kind = "upstream_http"
        status = error.status_code if isinstance(error, ProviderError) else error.response.status_code
        message = "上游服务暂不可用，请稍后重试"
    elif isinstance(error, httpx.RequestError):
        kind = "network"
        message = "服务连接失败，请稍后重试"
    else:
        kind = "internal"
        message = "操作失败，请稍后重试或联系客服"
    logger.error("operation=%s reference=%s kind=%s status=%s", operation, reference, kind, status)
    return f"{message}（错误编号：{reference}）"
