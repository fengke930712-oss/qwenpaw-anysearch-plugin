# -*- coding: utf-8 -*-
"""AnySearch Web Search & Extract plugin for QwenPaw (SDK 1.0).

Two complementary tools cover the full "find -> read" chain for an agent:

* ``anysearch_web_search`` calls ``POST /v1/search`` and returns ranked
  results with a short preview snippet.
* ``anysearch_extract_page`` calls ``POST /v1/extract`` and returns the
  cleaned Markdown body of a chosen URL.

AnySearch's search endpoint returns a ~250-character summary, not the page
body. Treating that summary as full text silently degrades research quality.
Exposing extraction as a first-class tool lets the agent decide when a source
needs to be read in full, instead of guessing from the snippet.

Zero configuration: anonymous access works out of the box (rate-limited per
client IP with a daily free quota). An optional API key raises the limits.
"""

import logging
from typing import Any

import httpx
from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.tools import ToolContext, ToolResult, ToolSpec

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://api.anysearch.com"
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RESULTS = 5
MIN_RESULTS = 1
MAX_RESULTS = 10
MAX_EXTRACT_CHARS = 50000


def _config_get(call: ToolContext, name: str, default: Any = None) -> Any:
    """Read a declared config field from the tool call context."""
    config = getattr(call, "config", None)
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if getter is None:
        return default
    try:
        value = getter(name)
    except Exception:  # noqa: BLE001 - config snapshot is host-provided
        return default
    return default if value is None or value == "" else value


def _config_secret(call: ToolContext, name: str) -> str:
    """Read a declared password config field, with a safe fallback."""
    config = getattr(call, "config", None)
    if config is None:
        return ""
    secret = getattr(config, "secret", None)
    if callable(secret):
        try:
            value = secret(name)
            if value:
                return str(value).strip()
        except Exception:  # noqa: BLE001
            pass
    value = _config_get(call, name, "")
    return str(value).strip() if value else ""


def _headers(call: ToolContext) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    api_key = _config_secret(call, "api_key")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _endpoint(call: ToolContext) -> str:
    value = _config_get(call, "endpoint", DEFAULT_ENDPOINT)
    return str(value).strip().rstrip("/") or DEFAULT_ENDPOINT


def _timeout(call: ToolContext) -> float:
    raw = _config_get(call, "timeout", DEFAULT_TIMEOUT)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def _clamp_max_results(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MAX_RESULTS
    return max(MIN_RESULTS, min(number, MAX_RESULTS))


def _envelope_error(envelope: Any) -> str:
    if not isinstance(envelope, dict):
        return "unexpected response payload"
    message = envelope.get("message") or "unknown error"
    request_id = envelope.get("request_id")
    return f"{message} (request_id: {request_id})" if request_id else str(message)


async def anysearch_web_search(
    call: ToolContext,
    arguments: dict,
) -> ToolResult:
    """Search the live web through AnySearch and return a readable result list.

    Args:
        call: Host-provided tool call context.
        arguments: Validated tool arguments (see ``input_schema``).

    Returns:
        ToolResult: Ranked results with URL, title, preview snippet, and a
        hint to call ``anysearch_extract_page`` for the full page body.
    """
    query = str(arguments.get("query") or "").strip()
    if not query:
        return ToolResult.text("Error: `query` must be a non-empty string.")

    max_results = _clamp_max_results(arguments.get("max_results", DEFAULT_MAX_RESULTS))
    payload: dict[str, Any] = {"query": query, "max_results": max_results}

    for key in ("tag", "zone", "language", "format"):
        value = arguments.get(key)
        if value is None or value == "":
            value = _config_get(call, f"default_{key}", None)
        if value:
            payload[key] = str(value).strip()

    params = _config_get(call, "params", None)
    if params:
        payload["params"] = params

    try:
        async with httpx.AsyncClient(timeout=_timeout(call)) as client:
            response = await client.post(
                f"{_endpoint(call)}/v1/search",
                headers=_headers(call),
                json=payload,
            )
            response.raise_for_status()
            envelope = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("AnySearch search failed: %s", exc)
        return ToolResult.text(f"AnySearch 检索失败：{exc}")

    if not isinstance(envelope, dict) or envelope.get("code") != 0:
        return ToolResult.text(f"AnySearch 检索返回错误：{_envelope_error(envelope)}")

    results = (envelope.get("data") or {}).get("results") or []
    if not isinstance(results, list) or not results:
        return ToolResult.text(f"AnySearch 对“{query}”没有返回结果。")

    lines = [
        f"AnySearch 检索结果：{query}（{max_results} 条上限）",
        "注意：以下 body 仅为摘要，不是网页正文；如需全文请调用 anysearch_extract_page(url=...)。",
        "",
    ]
    count = 0
    for item in results:
        if not isinstance(item, dict):
            continue
        href = item.get("url") or ""
        if not href:
            continue
        title = item.get("title") or href
        snippet = item.get("snippet") or item.get("content") or ""
        if isinstance(snippet, str):
            snippet = snippet.strip()
        else:
            snippet = ""
        count += 1
        lines.append(f"[{count}] {title}\nURL: {href}\n摘要: {snippet or '(无)'}\n")
        if count >= max_results:
            break

    if count == 0:
        return ToolResult.text("AnySearch 返回结果中缺少有效 URL。")
    return ToolResult.text("\n".join(lines).strip())


async def anysearch_extract_page(
    call: ToolContext,
    arguments: dict,
) -> ToolResult:
    """Extract the cleaned Markdown body of a public web page.

    Args:
        call: Host-provided tool call context.
        arguments: Validated tool arguments (see ``input_schema``).

    Returns:
        ToolResult: Page title, source URL and full cleaned text (truncated
        at ``MAX_EXTRACT_CHARS`` to protect the agent context window).
    """
    url = str(arguments.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return ToolResult.text("Error: `url` must start with http:// or https://")

    try:
        async with httpx.AsyncClient(timeout=_timeout(call)) as client:
            response = await client.post(
                f"{_endpoint(call)}/v1/extract",
                headers=_headers(call),
                json={"url": url},
            )
            response.raise_for_status()
            envelope = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("AnySearch extract failed for %s: %s", url, exc)
        return ToolResult.text(f"AnySearch 正文提取失败：{exc}")

    if not isinstance(envelope, dict) or envelope.get("code") != 0:
        return ToolResult.text(f"AnySearch 正文提取返回错误：{_envelope_error(envelope)}")

    data = envelope.get("data") or {}
    if not isinstance(data, dict):
        return ToolResult.text("AnySearch 正文提取返回了异常的数据结构。")

    content = data.get("content") or ""
    title = data.get("title") or url
    if not isinstance(content, str) or not content.strip():
        return ToolResult.text(f"AnySearch 未能从 {url} 提取到正文。")

    content = content.strip()
    truncated = len(content) > MAX_EXTRACT_CHARS
    if truncated:
        content = content[:MAX_EXTRACT_CHARS] + "\n\n[内容过长，已截断]"

    header = f"标题: {title}\n来源: {url}\n字符数: {len(content)}\n\n"
    return ToolResult.text(header + content)


_CONFIG_FIELDS = [
    {
        "name": "api_key",
        "label": "AnySearch API Key（可选）",
        "type": "password",
        "required": False,
        "placeholder": "留空即匿名访问",
        "help": "可选。不填也能使用匿名限额；填写后可提高速率与每日配额。",
    },
    {
        "name": "endpoint",
        "label": "API Endpoint",
        "type": "text",
        "required": False,
        "default": DEFAULT_ENDPOINT,
        "placeholder": DEFAULT_ENDPOINT,
        "help": "AnySearch API 根地址，一般无需修改。",
    },
    {
        "name": "timeout",
        "label": "Request Timeout (seconds)",
        "type": "number",
        "required": False,
        "default": DEFAULT_TIMEOUT,
        "placeholder": "30",
        "min": 5,
        "max": 180,
        "help": "单次请求超时秒数，默认 30。",
    },
    {
        "name": "default_language",
        "label": "Default Language（可选）",
        "type": "text",
        "required": False,
        "placeholder": "zh-CN",
        "help": "检索默认语言提示，例如 zh-CN、en-US。",
    },
    {
        "name": "default_zone",
        "label": "Default Zone（可选）",
        "type": "select",
        "required": False,
        "options": ["", "cn", "intl"],
        "default": "",
        "help": "检索区域提示：cn 或 intl。",
    },
]


class Plugin:
    """Register AnySearch search and extraction tools into QwenPaw."""

    def register(self, context: PluginContext) -> None:
        context.register_tool(
            ToolSpec(
                name="anysearch_web_search",
                description=(
                    "Search the live web via AnySearch. Returns ranked URLs, "
                    "titles and short preview snippets (not full page bodies); "
                    "follow up with anysearch_extract_page for full text."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search query in Chinese or English",
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Number of results (1-10)",
                            "minimum": MIN_RESULTS,
                            "maximum": MAX_RESULTS,
                            "default": DEFAULT_MAX_RESULTS,
                        },
                        "tag": {
                            "type": "string",
                            "description": "Optional vertical domain tag, e.g. finance.quote",
                        },
                        "zone": {
                            "type": "string",
                            "description": "Optional region hint: cn or intl",
                        },
                        "language": {
                            "type": "string",
                            "description": "Optional language hint, e.g. zh-CN",
                        },
                        "format": {
                            "type": "string",
                            "description": "Optional result format: markdown or json",
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                handler=anysearch_web_search,
                enabled=True,
                config_fields=_CONFIG_FIELDS,
            )
        )
        context.register_tool(
            ToolSpec(
                name="anysearch_extract_page",
                description=(
                    "Extract the full cleaned Markdown body and title of a "
                    "public web page URL via AnySearch /v1/extract."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "Public http:// or https:// page URL",
                        },
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                handler=anysearch_extract_page,
                enabled=True,
                config_fields=_CONFIG_FIELDS,
            )
        )
        logger.info("AnySearch Web Search & Extract plugin registered")


plugin = Plugin()
