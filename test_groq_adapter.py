# -*- coding: utf-8 -*-
"""Groq Adapter 離線單元測試（不需 API Key、不需安裝 openai 套件）。

    python -m unittest -v test_groq_adapter
實際連線測試：python test_model_tools.py --provider groq
"""
from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import patch

from backend.models import GroqAdapter, ModelAdapterError, OpenAICompatibleAdapter
from backend.model_router import GeminiChatError, ModelRouter


def fake_openai_module(store):
    mod = types.ModuleType("openai")

    class OpenAI:
        def __init__(self, **kwargs):
            store.update(kwargs)
    mod.OpenAI = OpenAI
    return mod


class TestGroqAdapter(unittest.TestCase):
    def test_uses_groq_endpoint_and_key(self):
        seen = {}
        with patch.dict(sys.modules, {"openai": fake_openai_module(seen)}), \
                patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test"}):
            adapter = GroqAdapter("openai/gpt-oss-20b")
        self.assertIsInstance(adapter, OpenAICompatibleAdapter)
        self.assertEqual(adapter.provider, "groq")
        self.assertEqual(adapter.model, "openai/gpt-oss-20b")
        self.assertEqual(seen["base_url"], "https://api.groq.com/openai/v1")
        self.assertEqual(seen["api_key"], "gsk_test")

    def test_missing_key_raises_without_leaking(self):
        env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY"}
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ModelAdapterError) as ctx:
                GroqAdapter("openai/gpt-oss-20b")
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("GROQ_API_KEY", str(ctx.exception))

    def test_chat_sends_tools_with_auto_choice(self):
        seen = {}
        with patch.dict(sys.modules, {"openai": fake_openai_module(seen)}):
            adapter = GroqAdapter("m", api_key="k")
        sent = {}
        adapter.client = types.SimpleNamespace(chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(create=lambda **kw: sent.update(kw) or "resp")))
        tools = [{"type": "function", "function": {"name": "calculate"}}]
        self.assertEqual(adapter.chat([{"role": "user", "content": "hi"}], tools=tools), "resp")
        self.assertEqual(sent["tools"], tools)
        self.assertEqual(sent["tool_choice"], "auto")
        self.assertEqual(sent["model"], "m")


class TestRouterGroq(unittest.TestCase):
    def test_provider_registered_with_default_model(self):
        self.assertIn("groq", ModelRouter.PROVIDERS)
        router = ModelRouter("groq")
        self.assertEqual(router.provider, "groq")
        self.assertEqual(router.model, os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"))

    def test_status_and_models_report_groq(self):
        router = ModelRouter("groq", "openai/gpt-oss-20b")
        self.assertIn("groq_key_configured", router.status())
        self.assertEqual(router.available_models()["groq"], ["openai/gpt-oss-20b"])

    def test_router_builds_groq_adapter(self):
        router = ModelRouter("groq", "openai/gpt-oss-20b")
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test"}):
            adapter = router._adapter("groq", "openai/gpt-oss-20b")
        self.assertIsInstance(adapter, GroqAdapter)

    def test_generate_without_key_is_clean_error_and_no_gemini_fallback(self):
        env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY"}
        router = ModelRouter("groq", "openai/gpt-oss-20b")
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, env, clear=True):
            with self.assertRaises(GeminiChatError) as ctx:
                router.generate([], "你好")
        self.assertEqual(ctx.exception.status, 503)

    def test_unknown_provider_still_rejected(self):
        with self.assertRaises(ValueError):
            ModelRouter("mock").configure("nope")


if __name__ == "__main__":
    unittest.main(verbosity=2)
