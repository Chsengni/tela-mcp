"""纯工具函数单测：只依赖标准库。"""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from tela_mcp.util import (
    apply_lora,
    compact,
    decode_b64_image,
    decode_data_uri,
    image_value,
    media_payload,
)


class TestDecodeB64Image(unittest.TestCase):
    def test_plain_b64(self):
        raw = b"\x89PNG fake"
        self.assertEqual(decode_b64_image(base64.b64encode(raw).decode()), raw)

    def test_data_uri(self):
        raw = b"abc"
        uri = "data:image/png;base64," + base64.b64encode(raw).decode()
        self.assertEqual(decode_b64_image(uri), raw)

    def test_invalid(self):
        for v in ("", None, "not-base64!!!", "data:image/png", 123):
            with self.subTest(v=v):
                self.assertIsNone(decode_b64_image(v))


class TestImageValue(unittest.TestCase):
    def test_prefers_b64_over_url(self):
        self.assertEqual(image_value({"b64_json": "B", "url": "U"}), "B")

    def test_url_fallback(self):
        self.assertEqual(image_value({"url": "U"}), "U")

    def test_non_dict(self):
        for v in (None, "x", 123, []):
            with self.subTest(v=v):
                self.assertIsNone(image_value(v))


class TestCompact(unittest.TestCase):
    def test_drops_none_only(self):
        out = compact({"a": 1}, b=2, c=None, d=0, e=False, f="")
        self.assertEqual(
            out, {"a": 1, "b": 2, "d": 0, "e": False, "f": ""}
        )

    def test_mutates_in_place(self):
        p = {"x": 1}
        compact(p, y=2)
        self.assertEqual(p, {"x": 1, "y": 2})


class TestMediaPayload(unittest.TestCase):
    def test_data_uri_passthrough(self):
        uri = "data:image/png;base64,iVBORw0KGgo="
        self.assertEqual(media_payload(uri), uri)

    def test_raw_base64_passthrough(self):
        b64 = base64.b64encode(b"0123456789abcdef").decode()
        self.assertEqual(media_payload(b64), b64)

    def test_local_file_becomes_data_uri(self):
        raw = b"\x89PNG\r\n\x1a\n fake png bytes"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ref.png"
            p.write_bytes(raw)
            out = media_payload(str(p))
            self.assertTrue(out.startswith("data:image/png;base64,"))
            self.assertEqual(decode_data_uri(out), raw)

    def test_local_file_with_modifier(self):
        raw = b"fake image"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sheet.png"
            p.write_bytes(raw)
            out = media_payload(f"{p}:0.92mp")
            self.assertTrue(out.startswith("data:image/png;base64,"))
            self.assertTrue(out.endswith(":0.92mp"))
            self.assertEqual(decode_data_uri(out), raw)

    def test_nonexistent_path_passthrough(self):
        self.assertEqual(media_payload("/tela/side/only.png"), "/tela/side/only.png")

    def test_oversized_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "big.png"
            p.write_bytes(b"x" * 100)
            with self.assertRaises(ValueError):
                media_payload(str(p), max_bytes=50)

    def test_decode_data_uri_invalid(self):
        self.assertIsNone(decode_data_uri("not a uri"))
        self.assertIsNone(decode_data_uri("data:image/png;base64,!!!"))


class TestApplyLora(unittest.TestCase):
    def test_none_lora_unchanged(self):
        self.assertEqual(apply_lora(["denoise=0.8"], None), ["denoise=0.8"])

    def test_clear_lora(self):
        self.assertEqual(apply_lora(None, "none"), ["lora=none"])

    def test_new_lora_inserts_none_first(self):
        # tela 要求 lora=none 在新 lora 之前，否则启动 LoRA 不会被清掉
        self.assertEqual(
            apply_lora(["denoise=0.8"], "new.safetensors:1.0:branch"),
            ["lora=none", "lora=new.safetensors:1.0:branch", "denoise=0.8"],
        )

    def test_strips_existing_lora_to_avoid_duplicates(self):
        self.assertEqual(
            apply_lora(["lora=old.safetensors:0.5", "cfg=7"], "new.safetensors:1.0"),
            ["lora=none", "lora=new.safetensors:1.0", "cfg=7"],
        )

    def test_case_insensitive_lora_key(self):
        self.assertEqual(
            apply_lora(["LORA=old", "x=1"], "none"),
            ["lora=none", "x=1"],
        )


if __name__ == "__main__":
    unittest.main()
