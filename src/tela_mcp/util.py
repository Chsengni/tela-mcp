"""纯工具函数：不依赖任何第三方库，便于独立测试与复用。"""
from __future__ import annotations

import base64
import binascii
import mimetypes
import re
from pathlib import Path
from typing import Any


def decode_b64_image(value: str) -> bytes | None:
    """解码 b64_json；兼容 data:image/...;base64, 前缀。返回 None 表示不是合法 base64。"""
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("data:"):
        if "," not in value:
            return None
        value = value.split(",", 1)[1]
    try:
        return base64.b64decode(value, validate=True)
    except Exception:
        return None


def image_value(item: Any) -> Any:
    """从 OpenAI 格式的 data item 里取 b64_json，缺失则回退 url。"""
    if not isinstance(item, dict):
        return None
    return item.get("b64_json") or item.get("url")


def compact(payload: dict[str, Any], **values: Any) -> dict[str, Any]:
    """只塞入非 None 字段，避免把 null 传给 tela 触发参数校验失败。"""
    for k, v in values.items():
        if v is not None:
            payload[k] = v
    return payload


def apply_lora(options: list[str] | None, lora: str | None) -> list[str]:
    """把 lora 覆盖项并入 tela 的 options 数组。

    tela 的坑（官方 Gotchas）：启动时 --lora 在同系列 model 的调用里会持续生效，
    要换成新 LoRA，必须在 options 里先出现 "lora=none"，再出现 "lora=新LoRA..."。
    本函数保证这个顺序，并去掉调用方已有的 lora= 项避免重复/顺序错乱。

    lora 的取值：
      - "none"            → 清除启动 LoRA，用 base 模型
      - "xxx.safetensors:1.0:branch" → 指定新 LoRA（权重:分支）
      - None              → 不动，沿用启动/默认配置
    """
    if lora is None:
        return list(options) if options else []

    result: list[str] = []
    for item in options or []:
        if not item.lstrip().lower().startswith("lora="):
            result.append(item)

    spec = lora.strip()
    if spec.lower() == "none":
        result.insert(0, "lora=none")
    else:
        # 先清启动 LoRA 再挂新的，确保覆盖生效
        result.insert(0, f"lora={spec}")
        result.insert(0, "lora=none")
    return result


# 媒体输入的三种形态，按此顺序判定：
_DATA_URI_RE = re.compile(r"^data:[^;,\s]*;base64,", re.IGNORECASE)
# 纯 base64：长度>=16 且字符集合法，前缀形如 "iVBORw0K"
_B64_RE = re.compile(r"^[A-Za-z0-9+/]{16,}={0,2}$")
# 路径修饰后缀，如 sheet.png:0.92mp  /  clip.mp4:w768  /  img.png:size
_MODIFIER_RE = re.compile(r":(?:[0-9.]+mp|w\d+|size|w\S+)$", re.IGNORECASE)


def media_payload(value: str, *, max_bytes: int = 64 * 1024 * 1024) -> str:
    """把媒体输入规范化成 tela 可直接消费的字符串。

    输入形态（自动判定）：
      1. data: URI      → 原样（已是内联数据）
      2. 纯 base64      → 原样（tela 接受 raw base64）
      3. 本地文件路径   → **读取文件内容转成 data URI**（真正的"上传"：从 MCP 端读，
                          不要求 tela 能访问该路径），支持末尾 :0.92mp / :w768 等修饰
      4. 其它/tela 侧路径 → 原样透传（让 tela 自己解析它那边的路径）

    这样无论 MCP 与 tela 是否同机，本地图片都能正确送到后端。
    """
    if not isinstance(value, str) or not value:
        return value

    if _DATA_URI_RE.match(value):
        return value
    if _B64_RE.match(value):
        return value

    # 拆出路径修饰后缀，如 "sheet.png:0.92mp" → ("sheet.png", ":0.92mp")
    modifier = ""
    path_text = value
    m = _MODIFIER_RE.search(value)
    if m:
        path_text = value[: m.start()]
        modifier = m.group(0)

    p = Path(path_text).expanduser()
    try:
        if not p.is_file():
            return value  # tela 侧路径，原样交给它解析
        size = p.stat().st_size
        if size > max_bytes:
            raise ValueError(
                f"图片过大（{size / 1024 / 1024:.1f} MB > {max_bytes / 1024 / 1024:.0f} MB）：{p}"
            )
        raw = p.read_bytes()
    except OSError:
        return value

    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}{modifier}"


def decode_data_uri(value: str) -> bytes | None:
    """从 data URI 中解出原始字节；不是 data URI 返回 None。

    兼容 tela 的修饰后缀，如 data:image/png;base64,AAAA:0.92mp 中的 :0.92mp。
    """
    if not isinstance(value, str) or not _DATA_URI_RE.match(value):
        return None
    b64 = _MODIFIER_RE.sub("", value.split(",", 1)[1])
    try:
        return base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return None
