"""audio.cpp HTTP 客户端：只封装本地 TTS 服务，不接触 TELA 推理后端。"""
from __future__ import annotations

from typing import Any

import httpx

from .config import Settings


class AudioCppAPIError(RuntimeError):
    """audio.cpp 返回的非 2xx 或连接失败。"""

    def __init__(self, status: int, message: str, payload: Any = None) -> None:
        super().__init__(f"audio.cpp HTTP {status}: {message}")
        self.status = status
        self.payload = payload


def _message(payload: Any) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or payload)
        if err:
            return str(err)
    return str(payload)[:500]


class AudioCppClient:
    """异步 audio.cpp 客户端；每次工具调用创建一个实例，无状态。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.audio_base_url,
            headers={"Accept": "application/json"},
            timeout=settings.audio_timeout,
        )

    async def __aenter__(self) -> "AudioCppClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        raw: bool = False,
    ) -> Any:
        try:
            resp = await self._client.request(method, path, json=json_body, params=params)
        except httpx.ConnectError as e:
            raise AudioCppAPIError(
                0, f"无法连接 audio.cpp ({self._settings.audio_base_url})，请确认 TTS 服务已启动"
            ) from e
        except httpx.TimeoutException as e:
            raise AudioCppAPIError(0, "请求 audio.cpp 超时，可调大 AUDIOCPP_TIMEOUT") from e
        except httpx.HTTPError as e:
            raise AudioCppAPIError(0, str(e)) from e

        if resp.status_code >= 400:
            try:
                payload: Any = resp.json()
            except Exception:
                payload = resp.text
            raise AudioCppAPIError(resp.status_code, _message(payload), payload)

        if raw:
            return resp.content, {k.lower(): v for k, v in resp.headers.items()}
        try:
            return resp.json()
        except Exception:
            return {"text": resp.text}

    async def list_models(self) -> Any:
        """GET /v1/models —— 列出 audio.cpp 已配置的模型。"""
        return await self._request("GET", "/v1/models")

    async def speak(self, payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
        """POST /v1/audio/speech —— 返回 WAV 字节与响应头。"""
        return await self._request("POST", "/v1/audio/speech", json_body=payload, raw=True)
