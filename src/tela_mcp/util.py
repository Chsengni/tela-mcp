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


# 媒体输入的三种形态，按此顺序判定：
_DATA_URI_RE = re.compile(r"^data:[^;,\s]*;base64,", re.IGNORECASE)
# 纯 base64：长度>=16 且字符集合法，前缀形如 "iVBORw0K"
_B64_RE = re.compile(r"^[A-Za-z0-9+/]{16,}={0,2}$")
# 路径修饰后缀，如 sheet.png:0.92mp  /  clip.mp4:w768  /  img.png:size
_MODIFIER_RE = re.compile(r":(?:[0-9.]+mp|w\d+|size|w\S+)$", re.IGNORECASE)

_FORBIDDEN_EXTS = frozenset({
    ".sh", ".bash", ".zsh", ".fish", ".ksh", ".csh",
    ".py", ".pyw", ".pyc", ".pyo",
    ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx",
    ".php", ".phtml", ".rb", ".pl", ".pm", ".lua", ".awk", ".sed",
    ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".vbs", ".vbe", ".wsf", ".wsh", ".hta",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".msi", ".com", ".scr",
    ".jar", ".war", ".class", ".app", ".deb", ".rpm", ".apk",
})

_FORBIDDEN_MIMES = frozenset({
    "text/x-python", "application/x-python-code",
    "text/x-shellscript", "application/x-sh", "application/x-shellscript", "application/x-csh",
    "application/javascript", "text/javascript", "application/ecmascript", "text/ecmascript",
    "application/x-httpd-php", "text/x-php",
    "application/x-ruby", "application/x-perl",
    "application/x-powershell", "text/vbscript", "application/x-bat",
    "application/x-msdownload", "application/x-dosexec", "application/x-executable",
    "application/x-sharedlib", "application/x-mach-binary", "application/java-archive",
})

_MACHO_MAGICS = (
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)


def _check_not_executable(*, filename: str = "", mime: str = "", raw: bytes | None = None) -> None:
    """拒绝可执行脚本与二进制可执行文件（按扩展名、MIME 与文件头检测）。"""
    if filename:
        ext = Path(filename).suffix.lower()
        if ext in _FORBIDDEN_EXTS:
            raise ValueError(f"禁止上传可执行脚本或二进制文件（扩展名 {ext}）: {filename}")
    if mime:
        clean_mime = mime.split(";", 1)[0].strip().lower()
        if clean_mime in _FORBIDDEN_MIMES:
            raise ValueError(f"禁止上传可执行脚本或二进制类型: {clean_mime}")
    if raw:
        head_stripped = raw[:256].lstrip()
        if head_stripped.startswith(b"#!"):
            raise ValueError("禁止上传可执行脚本（检测到 #! shebang）")
        if head_stripped[:5].lower() == b"<?php":
            raise ValueError("禁止上传可执行脚本（检测到 PHP 脚本头）")
        if raw.startswith(b"\x7fELF") or raw.startswith(b"MZ") or raw.startswith(_MACHO_MAGICS):
            raise ValueError("禁止上传二进制可执行文件")


def media_payload(value: str, *, max_bytes: int = 64 * 1024 * 1024) -> str:
    """把媒体输入规范化成 tela 可直接消费的字符串，并过滤可执行脚本/二进制。

    输入形态（自动判定）：
      1. data: URI      → 校验非可执行脚本后原样透传
      2. 纯 base64      → 校验非可执行脚本后原样透传
      3. 本地文件路径   → **读取文件内容转成 data URI**（真正的"上传"：从 MCP 端读，
                          不要求 tela 能访问该路径），支持末尾 :0.92mp / :w768 等修饰
      4. 其它/tela 侧路径 → 校验扩展名非可执行脚本后原样透传

    这样无论 MCP 与 tela 是否同机，本地图片都能正确送到后端。
    """
    if not isinstance(value, str) or not value:
        return value

    if _DATA_URI_RE.match(value):
        header = value.split(",", 1)[0]
        mime = header[5:].split(";", 1)[0] if header.lower().startswith("data:") else ""
        _check_not_executable(mime=mime, raw=decode_data_uri(value))
        return value
    if _B64_RE.match(value):
        _check_not_executable(raw=decode_b64_image(value))
        return value

    # 拆出路径修饰后缀，如 "sheet.png:0.92mp" → ("sheet.png", ":0.92mp")
    modifier = ""
    path_text = value
    m = _MODIFIER_RE.search(value)
    if m:
        path_text = value[: m.start()]
        modifier = m.group(0)

    p = Path(path_text).expanduser()
    _check_not_executable(filename=p.name)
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
    _check_not_executable(filename=p.name, mime=mime, raw=raw)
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
