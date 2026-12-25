"""配置：全部来自环境变量，优先 inline 值，其次 *_FILE 文件。

安全约定（对齐 tela 自己的 auth.h）：
- 密钥支持从文件读取，避免出现在 ps / shell history 里
- 拒绝 CR/LF 注入，空值视为未配置
- 支持多个入站 token（逗号分隔），便于轮换
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    """配置错误。"""


def _clean(value: str | None) -> str:
    """去掉首尾空白；拒绝内嵌换行。"""
    if value is None:
        return ""
    v = value.strip()
    if "\r" in v or "\n" in v:
        raise ConfigError("密钥不能包含 CR/LF 换行符")
    return v


def _read_secret_file(path: str) -> str:
    """从文件读取密钥，只取第一行，去掉换行。"""
    p = Path(path).expanduser()
    if p.is_dir():
        raise ConfigError(f"密钥文件路径是目录: {p}")
    try:
        raw = p.read_text(encoding="utf-8", errors="strict")
    except FileNotFoundError as e:
        raise ConfigError(f"密钥文件不存在: {p}") from e
    except OSError as e:
        raise ConfigError(f"密钥文件读取失败: {p}: {e}") from e
    if not raw:
        raise ConfigError(f"密钥文件为空: {p}")
    first = raw.splitlines()[0] if raw.splitlines() else ""
    return _clean(first)


def resolve_secret(inline: str | None = None, file: str | None = None, *, label: str) -> str:
    """解析单个密钥：inline 优先于 file，二者都空返回空串。"""
    a, b = _clean(inline), _clean(file)
    if a and b:
        raise ConfigError(f"{label}: 不要同时设置 {label} 和 {label}_FILE")
    if a:
        return a
    if b:
        return _read_secret_file(b)
    return ""


def load_dotenv(path: str = ".env") -> None:
    """极简 .env 加载：仅设置尚未存在的环境变量，不依赖第三方库。"""
    p = Path(path).expanduser()
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if k and k not in os.environ:
            os.environ[k] = v


@dataclass(frozen=True)
class Settings:
    """运行时配置。用 Settings.load() 构造。"""

    # tela serve 的地址
    tela_base_url: str
    # 出站：MCP -> tela 的 API Key
    tela_api_key: str
    tela_api_key_header: str  # "authorization" | "x-api-key"
    # 入站：客户端 -> MCP 的 Bearer Token 列表
    mcp_tokens: tuple[str, ...]
    require_auth: bool
    public_paths: tuple[str, ...]
    # 传输与输出
    transport: str
    host: str
    port: int
    output_dir: Path
    timeout: float
    # audio.cpp TTS 本地服务
    audio_base_url: str
    audio_timeout: float

    @classmethod
    def load(cls, *, env_file: str | None = None) -> "Settings":
        if env_file is None:
            env_file = os.getenv("ENV_FILE", ".env")
        load_dotenv(env_file)

        base_url = os.getenv("TELA_BASE_URL", "http://127.0.0.1:8765").rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            raise ConfigError("TELA_BASE_URL 必须以 http:// 或 https:// 开头")

        # 出站认证是强制的：调用 tela 后端必须带 key（Bearer 或 x-api-key 二选一）
        api_key = resolve_secret(
            os.getenv("TELA_API_KEY"), os.getenv("TELA_API_KEY_FILE"), label="TELA_API_KEY"
        )
        if not api_key:
            raise ConfigError(
                "调用 tela 后端必须认证：请设置 TELA_API_KEY 或 TELA_API_KEY_FILE"
            )
        header = os.getenv("TELA_API_KEY_HEADER", "authorization").strip().lower()
        if header not in ("authorization", "x-api-key"):
            raise ConfigError("TELA_API_KEY_HEADER 只能是 authorization 或 x-api-key")

        token_inline = os.getenv("MCP_AUTH_TOKEN", "")
        token_file = os.getenv("MCP_AUTH_TOKEN_FILE", "")
        raw_tokens: list[str] = []
        for item in resolve_secret(token_inline, token_file, label="MCP_AUTH_TOKEN").split(","):
            t = _clean(item)
            if t:
                raw_tokens.append(t)
        tokens = tuple(dict.fromkeys(raw_tokens))  # 去重保序

        transport = os.getenv("MCP_TRANSPORT", "stdio").strip().lower()
        if transport not in ("stdio", "streamable-http"):
            raise ConfigError("MCP_TRANSPORT 只能是 stdio 或 streamable-http")

        # 入站认证默认开启；stdio 无 HTTP 层，自动不适用
        require_auth = os.getenv("MCP_REQUIRE_AUTH", "auto").strip().lower()
        if require_auth not in ("auto", "1", "true", "0", "false"):
            raise ConfigError("MCP_REQUIRE_AUTH 只能是 auto / true / false")
        if require_auth == "auto":
            require_auth = "1" if transport == "streamable-http" else "0"
        enabled = require_auth in ("1", "true") and transport == "streamable-http"
        if enabled and not tokens:
            raise ConfigError(
                "HTTP 模式要求入站认证但未配置 MCP_AUTH_TOKEN / MCP_AUTH_TOKEN_FILE；"
                "如需关闭请显式设置 MCP_REQUIRE_AUTH=false"
            )

        public = tuple(
            p.strip()
            for p in os.getenv("MCP_PUBLIC_PATHS", "/healthz,/mcp/health").split(",")
            if p.strip()
        )

        try:
            port = int(os.getenv("MCP_PORT", "8000"))
            timeout = float(os.getenv("TELA_TIMEOUT", "300"))
            audio_timeout = float(os.getenv("AUDIOCPP_TIMEOUT", "300"))
        except ValueError as e:
            raise ConfigError("MCP_PORT / TELA_TIMEOUT / AUDIOCPP_TIMEOUT 必须是数字") from e

        audio_base_url = os.getenv("AUDIOCPP_BASE_URL", "http://127.0.0.1:18180").rstrip("/")
        if not audio_base_url.startswith(("http://", "https://")):
            raise ConfigError("AUDIOCPP_BASE_URL 必须以 http:// 或 https:// 开头")

        return cls(
            tela_base_url=base_url,
            tela_api_key=api_key,
            tela_api_key_header=header,
            mcp_tokens=tokens,
            require_auth=enabled,
            public_paths=public,
            transport=transport,
            host=os.getenv("MCP_HOST", "127.0.0.1"),
            port=port,
            output_dir=Path(os.getenv("TELA_OUTPUT_DIR", "./outputs")).expanduser().resolve(),
            timeout=timeout,
            audio_base_url=audio_base_url,
            audio_timeout=audio_timeout,
        )
