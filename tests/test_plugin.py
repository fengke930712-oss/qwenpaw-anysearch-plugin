# -*- coding: utf-8 -*-
"""Local verification for the AnySearch QwenPaw plugin.

The real QwenPaw SDK is injected as lightweight fakes so the plugin contract
can be tested without a full QwenPaw installation. Set ANYSEARCH_LIVE=1 to
also run an opt-in live smoke test against the public AnySearch API.
"""

import asyncio
import json
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _install_fake_sdk():
    if "qwenpaw.plugins.tools" in sys.modules:
        return

    class ToolResult:
        def __init__(self, text):
            self.text = text

        @classmethod
        def text(cls, text):
            return cls(text)

    class ToolSpec:
        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)

    class PluginContext:
        pass

    class ToolContext:
        pass

    qwenpaw = types.ModuleType("qwenpaw")
    plugins = types.ModuleType("qwenpaw.plugins")
    tools = types.ModuleType("qwenpaw.plugins.tools")
    plugins.PluginContext = PluginContext
    tools.ToolContext = ToolContext
    tools.ToolResult = ToolResult
    tools.ToolSpec = ToolSpec
    qwenpaw.plugins = plugins
    plugins.tools = tools
    sys.modules["qwenpaw"] = qwenpaw
    sys.modules["qwenpaw.plugins"] = plugins
    sys.modules["qwenpaw.plugins.tools"] = tools


_install_fake_sdk()
sys.path.insert(0, str(ROOT))
import main as plugin_main  # noqa: E402

REAL_ASYNC_CLIENT = plugin_main.httpx.AsyncClient


class FakeConfig:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, name):
        return self.values.get(name)

    def secret(self, name):
        return self.values.get(name, "")


class FakeCall:
    def __init__(self, values=None):
        self.config = FakeConfig(values)


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            raise httpx.HTTPStatusError(
                "HTTP error", request=None, response=None
            )

    def json(self):
        return self.payload


class FakeAsyncClient:
    calls = []
    next_response = None

    def __init__(self, timeout=None):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, headers=None, json=None):
        FakeAsyncClient.calls.append((url, headers, json, self.timeout))
        return FakeAsyncClient.next_response


@pytest.fixture(autouse=True)
def reset_fake_client(monkeypatch):
    FakeAsyncClient.calls = []
    FakeAsyncClient.next_response = None
    monkeypatch.setattr(plugin_main.httpx, "AsyncClient", FakeAsyncClient)


def test_manifest_is_valid():
    manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["id"] == "anysearch-tool"
    assert manifest["type"] == "tool"
    assert manifest["sdk"]["version"] == "1.0.0"
    assert "tools" in manifest["sdk"]["capabilities"]
    assert manifest["entry"]["backend"] == "main.py"


def test_register_exposes_two_tools():
    class Context:
        def __init__(self):
            self.tools = []

        def register_tool(self, spec):
            self.tools.append(spec)

    ctx = Context()
    plugin_main.plugin.register(ctx)
    assert [spec.name for spec in ctx.tools] == [
        "anysearch_web_search",
        "anysearch_extract_page",
    ]
    search_spec = ctx.tools[0]
    assert search_spec.input_schema["required"] == ["query"]
    assert search_spec.input_schema["properties"]["max_results"]["maximum"] == 10
    assert any(
        field["name"] == "api_key" and field["required"] is False
        for field in search_spec.config_fields
    )


def test_search_anonymous_payload_and_clamping():
    FakeAsyncClient.next_response = FakeResponse(
        {
            "code": 0,
            "data": {
                "results": [
                    {
                        "title": "Title 1",
                        "url": "https://example.com/1",
                        "snippet": "short preview",
                    },
                    {"title": "No URL"},
                    {
                        "title": "Title 2",
                        "url": "https://example.com/2",
                        "content": "another preview",
                    },
                ]
            },
        }
    )
    result = asyncio.run(
        plugin_main.anysearch_web_search(
            FakeCall({"default_zone": "cn"}),
            {"query": "测试查询", "max_results": 99, "language": "zh-CN"},
        )
    )
    url, headers, payload, timeout = FakeAsyncClient.calls[0]
    assert url == "https://api.anysearch.com/v1/search"
    assert "Authorization" not in headers
    assert payload["query"] == "测试查询"
    assert payload["max_results"] == 10
    assert payload["zone"] == "cn"
    assert payload["language"] == "zh-CN"
    assert "标题" not in result.text or "Title 1" in result.text
    assert "摘要，不是网页正文" in result.text
    assert "https://example.com/2" in result.text


def test_search_with_api_key_and_envelope_error():
    FakeAsyncClient.next_response = FakeResponse({"code": 4001, "message": "quota"})
    result = asyncio.run(
        plugin_main.anysearch_web_search(
            FakeCall({"api_key": "test-key", "timeout": 12}),
            {"query": "hello"},
        )
    )
    url, headers, payload, timeout = FakeAsyncClient.calls[0]
    assert headers["Authorization"] == "Bearer test-key"
    assert timeout == 12
    assert "quota" in result.text


def test_extract_page_returns_full_body():
    FakeAsyncClient.next_response = FakeResponse(
        {
            "code": 0,
            "data": {"title": "Example", "content": "# Heading\n" + "正文" * 100},
        }
    )
    result = asyncio.run(
        plugin_main.anysearch_extract_page(
            FakeCall(), {"url": "https://example.com/article"}
        )
    )
    url, headers, payload, timeout = FakeAsyncClient.calls[0]
    assert url == "https://api.anysearch.com/v1/extract"
    assert payload == {"url": "https://example.com/article"}
    assert "标题: Example" in result.text
    assert "正文" in result.text


def test_extract_rejects_invalid_url():
    result = asyncio.run(
        plugin_main.anysearch_extract_page(FakeCall(), {"url": "ftp://example.com"})
    )
    assert "http://" in result.text
    assert not FakeAsyncClient.calls


@pytest.mark.skipif(
    os.environ.get("ANYSEARCH_LIVE") != "1",
    reason="opt-in live API smoke test",
)
def test_live_search_then_extract(monkeypatch):
    monkeypatch.setattr(plugin_main.httpx, "AsyncClient", REAL_ASYNC_CLIENT)

    async def run():
        async with REAL_ASYNC_CLIENT(timeout=30) as client:
            response = await client.post(
                "https://api.anysearch.com/v1/search",
                json={"query": "OpenAI", "max_results": 1},
            )
            envelope = response.json()
            assert envelope.get("code") == 0
            first_url = envelope["data"]["results"][0]["url"]
        extract = await plugin_main.anysearch_extract_page(
            FakeCall(), {"url": first_url}
        )
        assert "字符数" in extract.text

    asyncio.run(run())
