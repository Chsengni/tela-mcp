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
# 单个修饰后缀 token（支持链式组合，如 :0.92mp:w0:prompt、:39:at=0:no-audio:soft、:invert:grow=8:feather=12）
_SIZE_TOKEN_RE = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?mp|\d+x\d+|match|max)$", re.IGNORECASE)
_WINDOW_TOKEN_RE = re.compile(r"^w[0-9]+(?:[-,][0-9]+)*$", re.IGNORECASE)
_MODIFIER_TOKEN_RE = re.compile(
    r"^(?:"
    r"[0-9]+(?:\.[0-9]+)?mp|\d+x\d+|match|max|prompt|size|"
    r"w\d+(?:[-,]\d+)*|"
    r"invert|grow=\d+|feather=\d+|"
    r"\d+|at=\d+|no-audio|soft"
    r")$",
    re.IGNORECASE,
)


def _split_trailing_modifiers(value: str, *, is_path: bool = True) -> tuple[str, list[str]]:
    """从末尾剥离合法的 tela 路径/媒体修饰符，避免误切 Windows 盘符或目录名。"""
    end = len(value)
    sep = max(value.rfind("/"), value.rfind("\\")) if is_path else -1
    drive_relative = is_path and len(value) > 1 and value[1] == ":" and value[0].isalpha()
    tokens: list[str] = []
    while True:
        colon = value.rfind(":", 0, end)
        if colon < 0:
            break
        if drive_relative and colon == 1:
            break
        if sep >= 0 and colon <= sep:
            break
        token = value[colon + 1 : end]
        if _MODIFIER_TOKEN_RE.match(token):
            tokens.append(token)
            end = colon
        else:
            break
    tokens.reverse()
    return value[:end], tokens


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
                          不要求 tela 能访问该路径），支持链式修饰后缀（如 :0.92mp、:w0:max、:39:soft）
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

    # 拆出末尾链式修饰后缀，如 "sheet.png:0.92mp:w0" → ("sheet.png", ["0.92mp", "w0"])
    path_text, tokens = _split_trailing_modifiers(value)
    modifier = (":" + ":".join(tokens)) if tokens else ""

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


def ref_payload(
    value: str | dict[str, Any], *, max_bytes: int = 64 * 1024 * 1024
) -> str | dict[str, Any]:
    """规范化 refs / images 单项，支持字符串与 tela 0.5.21+ 结构化对象。

    - 若传入结构化 dict（如 {"data": "/path/face.png", "size": "max", "window": "0-1", "prompt_only": True}），
      对 data 执行 media_payload 上传，并保留其余修饰键。
    - 若传入字符串且经 media_payload 转成了带修饰后缀的 data URI（如 "face.png:0.92mp:w0:prompt"），
      自动转换为 tela serve 要求的 JSON 结构化 ref 对象，避免 base64 解码因尾部修饰符失败。
    """
    if isinstance(value, dict):
        if "data" not in value or not isinstance(value["data"], str) or not value["data"]:
            raise ValueError("结构化 ref 对象必须包含非空字符串字段 'data'")
        out = dict(value)
        out["data"] = media_payload(value["data"], max_bytes=max_bytes)
        return out

    resolved = media_payload(value, max_bytes=max_bytes)
    if not isinstance(resolved, str) or not _DATA_URI_RE.match(resolved):
        return resolved

    comma = resolved.find(",")
    body = resolved[comma + 1 :]
    base_b64, tokens = _split_trailing_modifiers(body, is_path=False)
    if not tokens:
        return resolved

    obj: dict[str, Any] = {"data": resolved[: comma + 1] + base_b64}
    for tok in tokens:
        low = tok.lower()
        if low == "prompt":
            obj["prompt_only"] = True
        elif _SIZE_TOKEN_RE.match(tok):
            obj["size"] = tok
        elif _WINDOW_TOKEN_RE.match(tok):
            obj["window"] = tok
        else:
            # 未知或非 ref 修饰符时退回原始字符串
            return resolved
    return obj


def shot_payload(
    shot: dict[str, Any], *, max_bytes: int = 64 * 1024 * 1024
) -> dict[str, Any]:
    """规范化 tela 0.5.26+ 多镜头 shots 数组中的单个镜头对象，自动上传本地媒体路径。"""
    if not isinstance(shot, dict):
        raise ValueError("shots 数组中的每一项必须是 JSON 对象")
    out = dict(shot)
    for key in ("refs", "images", "videos", "audios"):
        val = out.get(key)
        if val is None:
            continue
        if isinstance(val, list):
            out[key] = [ref_payload(item, max_bytes=max_bytes) for item in val]
        elif isinstance(val, (str, dict)):
            out[key] = ref_payload(val, max_bytes=max_bytes)
    for key in ("first_frame", "last_frame", "remake", "dub", "mask", "inpaint_mask", "control", "canvas"):
        val = out.get(key)
        if isinstance(val, str) and val:
            out[key] = media_payload(val, max_bytes=max_bytes)
    ext = out.get("extend")
    if isinstance(ext, list):
        out["extend"] = [media_payload(e, max_bytes=max_bytes) if isinstance(e, str) else e for e in ext]
    elif isinstance(ext, str) and ext:
        out["extend"] = media_payload(ext, max_bytes=max_bytes)
    return out


def decode_data_uri(value: str) -> bytes | None:
    """从 data URI 中解出原始字节；不是 data URI 返回 None。

    兼容 tela 的修饰后缀，如 data:image/png;base64,AAAA:0.92mp 中的 :0.92mp。
    """
    if not isinstance(value, str) or not _DATA_URI_RE.match(value):
        return None
    b64, _ = _split_trailing_modifiers(value.split(",", 1)[1], is_path=False)
    try:
        return base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return None
