"""认证逻辑单测：只依赖标准库，无需安装 mcp / starlette / httpx。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tela_mcp.auth_core import extract_bearer, token_matches, upstream_auth_headers
from tela_mcp.config import ConfigError, Settings, resolve_secret

NO_ENV_FILE = "/definitely/not/existing/.env"


def stub_settings(key: str, header: str = "authorization") -> SimpleNamespace:
    return SimpleNamespace(tela_api_key=key, tela_api_key_header=header)


class TestBearerParsing(unittest.TestCase):
    def test_case_insensitive_scheme(self):
        for h in ("Bearer tok", "bearer tok", "BEARER tok", "  bearer  tok  "):
            with self.subTest(h=h):
                self.assertEqual(extract_bearer(h), "tok")

    def test_invalid_headers(self):
        for h in (None, "", "Basic abc", "Bearer", "bearer", "bearertok"):
            with self.subTest(h=h):
                self.assertEqual(extract_bearer(h), "")


class TestTokenMatching(unittest.TestCase):
    def test_multiple_tokens(self):
        self.assertTrue(token_matches("b", ("a", "b", "c")))
        self.assertFalse(token_matches("d", ("a", "b", "c")))
        self.assertFalse(token_matches("a", ()))
        self.assertFalse(token_matches("", ("a",)))

    def test_exact_length(self):
        self.assertFalse(token_matches("abc", ("abcd",)))
        self.assertFalse(token_matches("abcd", ("abc",)))


class TestSecretResolution(unittest.TestCase):
    def test_inline_and_file_are_mutually_exclusive(self):
        with self.assertRaises(ConfigError):
            resolve_secret("a", "/tmp/key", label="TEST")

    def test_crlf_rejected(self):
        with self.assertRaises(ConfigError):
            resolve_secret("a\nb", None, label="TEST")

    def test_read_from_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "key"
            p.write_text("file-secret\n", encoding="utf-8")
            self.assertEqual(resolve_secret(None, str(p), label="TEST"), "file-secret")


class TestUpstreamAuth(unittest.TestCase):
    def test_bearer_header(self):
        self.assertEqual(
            upstream_auth_headers(stub_settings("K")), {"Authorization": "Bearer K"}
        )

    def test_x_api_key_header(self):
        self.assertEqual(
            upstream_auth_headers(stub_settings("K", "x-api-key")), {"x-api-key": "K"}
        )

    def test_no_key_raises(self):
        with self.assertRaises(RuntimeError):
            upstream_auth_headers(stub_settings(""))


class TestSettingsMandatoryAuth(unittest.TestCase):
    def test_missing_api_key_fails_closed(self):
        env = {"TELA_BASE_URL": "http://127.0.0.1:8765", "MCP_TRANSPORT": "stdio"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigError):
                Settings.load(env_file=NO_ENV_FILE)

    def test_api_key_required_even_without_inbound_auth(self):
        env = {
            "TELA_API_KEY": "K",
            "MCP_TRANSPORT": "streamable-http",
            "MCP_REQUIRE_AUTH": "false",
        }
        with patch.dict(os.environ, env, clear=True):
            s = Settings.load(env_file=NO_ENV_FILE)
            self.assertEqual(s.tela_api_key, "K")
            self.assertFalse(s.require_auth)

    def test_http_mode_requires_inbound_token_by_default(self):
        env = {"TELA_API_KEY": "K", "MCP_TRANSPORT": "streamable-http"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigError):
                Settings.load(env_file=NO_ENV_FILE)

    def test_stdio_mode_no_inbound_token_needed(self):
        env = {"TELA_API_KEY": "K", "MCP_TRANSPORT": "stdio"}
        with patch.dict(os.environ, env, clear=True):
            s = Settings.load(env_file=NO_ENV_FILE)
            self.assertFalse(s.require_auth)


if __name__ == "__main__":
    unittest.main()
