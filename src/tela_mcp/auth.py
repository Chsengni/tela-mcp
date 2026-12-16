"""认证中间件：入站 Bearer 校验。

入站：HTTP 模式下所有请求都必须带 Authorization: Bearer <token>（可配多个轮换）。
     使用 hmac.compare_digest 常量时间比较，避免时序侧信道。
出站：由 auth_core.upstream_auth_headers 负责，强制携带 API Key。
"""
from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .auth_core import extract_bearer, token_matches, verify_download_signature  # noqa: F401  —— 对外保留导入路径

_UNAUTHORIZED_BODY = {
    "error": {
        "type": "authentication_error",
        "code": "invalid_api_key",
        "message": "Missing or invalid Bearer token",
    }
}


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """ASGI 中间件：校验客户端 Bearer token。

    public_paths 中的路径与 /healthz、/mcp/health 一样免认证，便于探活。
    """

    def __init__(
        self,
        app,
        *,
        tokens: tuple[str, ...],
        public_paths: tuple[str, ...] = (),
        enabled: bool = True,
    ) -> None:
        super().__init__(app)
        self._tokens = tokens
        self._public = frozenset(public_paths)
        self._enabled = enabled

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if not self._enabled or request.url.path in self._public:
            return await call_next(request)

        if request.url.path.startswith("/outputs/"):
            filename = request.url.path[len("/outputs/"):]
            if "/" not in filename and verify_download_signature(
                filename,
                request.query_params.get("exp"),
                request.query_params.get("sig"),
                self._tokens,
            ):
                return await call_next(request)

        token = extract_bearer(request.headers.get("authorization"))
        if not token_matches(token, self._tokens):
            return JSONResponse(
                status_code=401,
                content=_UNAUTHORIZED_BODY,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)
