"""纯工具函数单测：只依赖标准库。"""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from tela_mcp.util import (
    compact,
    decode_b64_image,
    decode_data_uri,
    image_value,
    media_payload,
    ref_payload,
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

    def test_local_file_with_chained_extend_and_mask_modifiers(self):
        raw = b"fake video bytes"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "intro.mp4"
            p.write_bytes(raw)
            out = media_payload(f"{p}:39:at=0:no-audio:soft")
            self.assertTrue(out.startswith("data:video/mp4;base64,"))
            self.assertTrue(out.endswith(":39:at=0:no-audio:soft"))
            self.assertEqual(decode_data_uri(out), raw)

            m = Path(d) / "mask.png"
            m.write_bytes(b"fake mask")
            out_m = media_payload(f"{m}:invert:grow=8:feather=12")
            self.assertTrue(out_m.endswith(":invert:grow=8:feather=12"))
            self.assertEqual(decode_data_uri(out_m), b"fake mask")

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


class TestRefPayload(unittest.TestCase):
    def test_plain_local_file_stays_string(self):
        raw = b"plain ref"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "face.png"
            p.write_bytes(raw)
            out = ref_payload(str(p))
            self.assertIsInstance(out, str)
            self.assertEqual(decode_data_uri(out), raw)

    def test_local_file_with_modifiers_becomes_structured_ref(self):
        raw = b"modified ref"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "face.png"
            p.write_bytes(raw)
            out = ref_payload(f"{p}:0.92mp:w0-2:prompt")
            self.assertIsInstance(out, dict)
            self.assertEqual(out["size"], "0.92mp")
            self.assertEqual(out["window"], "w0-2")
            self.assertIs(out["prompt_only"], True)
            self.assertTrue(out["data"].startswith("data:image/png;base64,"))
            self.assertEqual(decode_data_uri(out["data"]), raw)

    def test_structured_dict_uploads_local_data(self):
        raw = b"dict ref"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sheet.png"
            p.write_bytes(raw)
            out = ref_payload({"data": str(p), "size": "max", "prompt_only": True})
            self.assertEqual(out["size"], "max")
            self.assertIs(out["prompt_only"], True)
            self.assertEqual(decode_data_uri(out["data"]), raw)

    def test_structured_dict_requires_data(self):
        with self.assertRaises(ValueError):
            ref_payload({"size": "max"})


class TestShotPayload(unittest.TestCase):
    def test_uploads_media_inside_shot(self):
        from tela_mcp.util import shot_payload

        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "face.png"
            img.write_bytes(b"pngbytes")
            clip = Path(d) / "intro.mp4"
            clip.write_bytes(b"mp4bytes")
            out = shot_payload({
                "prompt": "shot 1",
                "frames": 73,
                "refs": [f"{img}:0.92mp"],
                "first_frame": str(img),
                "extend": f"{clip}:39:soft",
            })
            self.assertEqual(out["prompt"], "shot 1")
            self.assertEqual(out["frames"], 73)
            self.assertIsInstance(out["refs"][0], dict)
            self.assertEqual(out["refs"][0]["size"], "0.92mp")
            self.assertEqual(decode_data_uri(out["refs"][0]["data"]), b"pngbytes")
            self.assertEqual(decode_data_uri(out["first_frame"]), b"pngbytes")
            self.assertTrue(out["extend"].endswith(":39:soft"))
            self.assertEqual(decode_data_uri(out["extend"]), b"mp4bytes")

    def test_rejects_non_dict_shot(self):
        from tela_mcp.util import shot_payload

        with self.assertRaises(ValueError):
            shot_payload("not a dict")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
