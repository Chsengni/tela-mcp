"""认证纯函数：不依赖 starlette / httpx，便于独立测试。

- extract_bearer：解析 Authorization header（scheme 大小写不敏感）
- token_matches：常量时间比较，降低时序侧信道风险
- upstream_auth_headers：构造发往 tela 的强制认证 header
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Iterable, TYPE_CHECKING

if TYPE_CHECKING:
    from .config import Settings


def extract_bearer(header: str | None) -> str:
    """从 Authorization header 提取 Bearer token；无/非法返回空串。"""
    if not header:
        return ""
    parts = header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def token_matches(presented: str, valid_tokens: Iterable[str]) -> bool:
    """常量时间比较：即使命中也不提前返回。"""
    candidates = list(valid_tokens)
    if not candidates or not presented:
        return False
    matched = False
    for token in candidates:
        if hmac.compare_digest(presented.encode("utf-8"), token.encode("utf-8")):
            matched = True
    return matched


def upstream_auth_headers(settings: "Settings") -> dict[str, str]:
    """构造发往 tela 的认证 header。

    调用后端强制认证：未配置 key 直接抛错，绝不发出匿名请求。
    """
    if not settings.tela_api_key:
        raise RuntimeError("调用 tela 后端必须认证：TELA_API_KEY 未配置")
    if settings.tela_api_key_header == "x-api-key":
        return {"x-api-key": settings.tela_api_key}
    return {"Authorization": f"Bearer {settings.tela_api_key}"}


def sign_download_path(filename: str, secret: str, ttl_seconds: int = 3600) -> tuple[int, str]:
    """为输出文件生成带过期时间的 HMAC-SHA256 签名。"""
    exp = int(time.time()) + ttl_seconds
    msg = f"{filename}:{exp}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return exp, sig


def verify_download_signature(
    filename: str,
    exp_str: str | None,
    sig: str | None,
    valid_tokens: Iterable[str],
) -> bool:
    """校验输出文件下载签名；常量时间比较，且要求未过期。"""
    if not filename or not exp_str or not sig:
        return False
    try:
        exp = int(exp_str)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    msg = f"{filename}:{exp}".encode("utf-8")
    candidates = list(valid_tokens)
    matched = False
    for token in candidates:
        expected = hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig.encode("utf-8"), expected.encode("utf-8")):
            matched = True
    return matched
