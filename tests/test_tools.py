"""工具层静态单测：用 AST 解析 server.py，验证新字段签名与 body 构造。

不导入 server.py（依赖 mcp/third-party），纯标准库，避免本机装依赖。
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "src" / "tela_mcp" / "server.py"


def _func_node(name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"函数 {name} 不存在")


def _params(name: str) -> set[str]:
    fn = _func_node(name)
    return {a.arg for a in fn.args.args}


def _compact_keys(name: str) -> set[str]:
    """取函数里 _compact(...) 调用的关键字参数名 + 第一个 dict 字面量的键。"""
    fn = _func_node(name)
    keys: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_compact":
            for kw in node.keywords:
                keys.add(kw.arg)
            for arg in node.args:
                if isinstance(arg, ast.Dict):
                    for k in arg.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            keys.add(k.value)
    return keys


class TestNewFieldSignatures(unittest.TestCase):
    def test_generate_image_has_new_params(self):
        p = _params("tela_generate_image")
        for name in (
            "prompt_neg", "controlnet", "control", "upscaler",
            "latent_upscaler", "n", "output_compression",
        ):
            with self.subTest(name=name):
                self.assertIn(name, p)

    def test_edit_image_has_new_params(self):
        p = _params("tela_edit_image")
        for name in (
            "prompt_neg", "n", "output_format", "output_compression",
            "mask_invert", "mask_grow", "mask_feather",
            "controlnet", "control", "upscaler",
        ):
            with self.subTest(name=name):
                self.assertIn(name, p)

    def test_submit_video_has_new_params(self):
        p = _params("tela_submit_video")
        for name in (
            "seconds", "prompt_neg", "crf", "pix_fmt", "window_frames",
            "first_frame", "last_frame", "remake", "extend", "dub",
            "guidance", "slg", "mask", "mask_invert", "mask_grow", "mask_feather",
            "dial", "controlnet", "control", "upscaler", "latent_upscaler",
        ):
            with self.subTest(name=name):
                self.assertIn(name, p)

    def test_removed_params_stay_gone(self):
        p = _params("tela_submit_video")
        for name in ("videos", "audios"):
            with self.subTest(name=name):
                self.assertNotIn(name, p)

    def test_list_videos_tool_exists(self):
        p = _params("tela_list_videos")
        self.assertTrue({"limit", "after", "order"} <= p)

    def test_v0522_tools_exist(self):
        self.assertEqual(_params("tela_list_refmods"), set())
        p = _params("tela_remix_video")
        for name in (
            "video_id", "prompt", "model", "size", "frames", "seconds",
            "seed", "steps", "cfg", "sampler", "audio", "prompt_neg",
            "crf", "pix_fmt", "guidance", "slg", "upscaler", "latent_upscaler", "options",
        ):
            with self.subTest(name=name):
                self.assertIn(name, p)


class TestBodyConstruction(unittest.TestCase):
    def test_generate_image_forwards_new_fields(self):
        keys = _compact_keys("tela_generate_image")
        for k in (
            "prompt_neg", "controlnet", "control", "upscaler",
            "latent_upscaler", "n", "output_compression",
        ):
            with self.subTest(k=k):
                self.assertIn(k, keys)
        for k in ("quant", "vram-budget", "preset"):
            self.assertNotIn(k, keys)

    def test_edit_image_forwards_new_fields(self):
        keys = _compact_keys("tela_edit_image")
        for k in (
            "prompt_neg", "n", "output_format", "output_compression",
            "mask_invert", "mask_grow", "mask_feather",
            "controlnet", "control", "upscaler",
        ):
            with self.subTest(k=k):
                self.assertIn(k, keys)

    def test_submit_video_forwards_new_fields(self):
        keys = _compact_keys("tela_submit_video")
        for k in (
            "seconds", "prompt_neg", "crf", "pix_fmt", "window_frames",
            "first_frame", "last_frame", "remake", "extend", "dub",
            "guidance", "slg", "mask", "mask_invert", "mask_grow", "mask_feather",
            "dial", "controlnet", "control", "upscaler", "latent_upscaler",
        ):
            with self.subTest(k=k):
                self.assertIn(k, keys)
        for k in ("quant", "videos", "audios"):
            self.assertNotIn(k, keys)

    def test_remix_video_forwards_fields(self):
        keys = _compact_keys("tela_remix_video")
        for k in (
            "prompt", "model", "size", "frames", "seconds",
            "guidance", "slg", "upscaler", "latent_upscaler",
        ):
            with self.subTest(k=k):
                self.assertIn(k, keys)
        for k in ("quant",):
            self.assertNotIn(k, keys)




    def test_v0525_fields(self):
        for fn_name in ("tela_generate_image", "tela_edit_image"):
            p = _params(fn_name)
            k = _compact_keys(fn_name)
            for field in ("lora", "spectral", "step_cache"):
                with self.subTest(fn=fn_name, field=field):
                    self.assertIn(field, p)
                    self.assertIn(field, k)
        for fn_name in ("tela_submit_video", "tela_remix_video"):
            p = _params(fn_name)
            k = _compact_keys(fn_name)
            for field in ("lora", "spectral", "step_cache", "video_codec"):
                with self.subTest(fn=fn_name, field=field):
                    self.assertIn(field, p)
                    self.assertIn(field, k)

    def test_v0526_tools_and_fields(self):
        p_prev = _params("tela_get_video_preview")
        self.assertTrue({"video_id", "save_to_disk", "ctx"} <= p_prev)

        p_sub = _params("tela_submit_video")
        k_sub = _compact_keys("tela_submit_video")
        for field in ("prompt", "shots", "preview", "video_preset"):
            with self.subTest(fn="tela_submit_video", field=field):
                self.assertIn(field, p_sub)
                self.assertIn(field, k_sub)

        p_rmx = _params("tela_remix_video")
        k_rmx = _compact_keys("tela_remix_video")
        for field in ("preview", "video_preset"):
            with self.subTest(fn="tela_remix_video", field=field):
                self.assertIn(field, p_rmx)
                self.assertIn(field, k_rmx)


if __name__ == "__main__":
    unittest.main()
