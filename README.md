# AnySearch Web Search & Extract — QwenPaw 工具插件

零配置实时联网检索 + 网页正文提取双工具。面向 QwenPaw / AgentScope Platform 的工具插件，遵循 QwenPaw Public Plugin SDK 1.0（`capabilities: ["tools"]`）。

## 解决什么真实问题

多数 Agent 搜索工具只返回约 150–250 字的摘要。模型一旦把摘要当成原文，研究报告、竞品分析、代码调研就会出现"引用了却没读全文"的静默失真。

AnySearch 提供两个分工明确的端点，本插件把它们暴露为一条可组合的「检索 → 精读」链路：

| 工具 | 端点 | 返回 | 说明 |
|---|---|---|---|
| `anysearch_web_search` | `POST /v1/search` | 标题、URL、摘要、排名 | 摘要明确标注「不是正文」，引导 Agent 决定是否需要精读 |
| `anysearch_extract_page` | `POST /v1/extract` | 标题、完整 Markdown 正文 | 正文超长自动截断至 50,000 字符，保护上下文窗口 |

**实测对比**：查询 `QwenPaw AgentScope 插件` 返回第一条 `https://qwenpaw.agentscope.io/`，搜索摘要仅 **156 字符**，调用 `anysearch_extract_page` 提取出的正文为 **14,565 字符**——差了 93 倍。这就是拆成两个工具而不是把摘要塞进正文的工程理由。

## 核心特性

- **零配置可用**：匿名访问 `/v1/search` 与 `/v1/extract`，无需注册或填 Key；可选填 `api_key` 提高速率与每日配额。
- **纯云端、零本地算力**：仅一次异步 `httpx` 请求，i5-3470 这类老机器也能秒级响应。
- **故障降级**：HTTP 错误、JSON 异常、业务 `code != 0` 全部返回人类可读文本，不抛异常打断 Agent 会话。
- **垂直领域检索**：支持 `tag`、`params`、`zone`、`language`、`format`，同一套工具覆盖通用检索与垂类检索（财经、学术、安全、法律、代码等）。
- **多框架同源**：与 `fengke930712-oss/gpt-researcher-anysearch`（GPT Researcher 独立检索器/抓取器插件，40 项测试通过）共享同一条 AnySearch API 能力和错误降级语义。

## 安装

```bash
# 从本地目录安装
qwenpaw plugin install /path/to/anysearch-tool

# 或从公开 ZIP 安装
qwenpaw plugin install https://cdn.jsdelivr.net/gh/fengke930712-oss/qwenpaw-anysearch-plugin@main/anysearch-tool.zip
```

依赖：`httpx>=0.24.0`。安装后在工具设置中配置（全部可选）：

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `api_key` | password | 空（匿名） | 可选，提高速率与配额 |
| `endpoint` | text | `https://api.anysearch.com` | API 根地址 |
| `timeout` | number | `30` | 请求超时秒数（5–180） |
| `default_language` | text | 空 | 默认语言提示，如 `zh-CN` |
| `default_zone` | select | 空 | `cn` / `intl` |

## 三个可复现案例

### 案例 1｜中文事实检索（零配置匿名）

- **要解决的问题**：不填任何密钥，让 Agent 获取中文实时网页结果。
- **输入**：`anysearch_web_search(query="QwenPaw AgentScope 插件", max_results=2)`
- **操作步骤**：安装插件 → 不填写 `api_key` → 在对话中调用上述工具。
- **预期结果**：返回 2 条带标题、URL、摘要的结果；响应中不携带 `Authorization` 头；结果明确提示摘要非正文。
- **实际运行结果**（2026-12-30 实测）：`code=0`，返回 2 条：`QwenPaw — Works for you, grows with you. - AgentScope`（`https://qwenpaw.agentscope.io/`，摘要 156 字符）与 `agentscope-ai/QwenPaw: Your Personal AI Assistant; easy ...`（GitHub 仓库，摘要 152 字符）。

### 案例 2｜从摘要到全文的精读链路

- **要解决的问题**：把案例 1 的第一条结果读成可引用的完整正文，而不是拿 156 字摘要充数。
- **输入**：`anysearch_extract_page(url="https://qwenpaw.agentscope.io/")`
- **操作步骤**：复制案例 1 返回的 URL → 调用正文提取工具。
- **预期结果**：返回页面标题、来源 URL、字符数与完整 Markdown 正文。
- **实际运行结果**（2026-12-30 实测）：`code=0`，标题 `QwenPaw — Works for you, grows with you.`，输出包含 `字符数` 与完整正文，实测提取 **14,565 字符**。

### 案例 3｜参数钳制与故障降级

- **要解决的问题**：模型传入越界参数或服务端失败时，不能让整个 Agent 会话崩溃。
- **输入**：`anysearch_web_search(query="hello", max_results=99)`（配合 `api_key` 与 `timeout=12`）；以及服务端返回 `{"code": 4001, "message": "quota"}` 的场景。
- **操作步骤**：本地运行 `pytest -q tests/test_plugin.py`。
- **预期结果**：`max_results=99` 被钳制到 API 上限 `10`；带 Key 时请求头含 `Bearer <key>`；业务错误返回可读文本而非异常堆栈。
- **实际运行结果**：`7 passed`（含 6 项单元测试 + 1 项 opt-in 真实 API 端到端测试 `ANYSEARCH_LIVE=1`）。

## 本地验证

```bash
pip install -r requirements.txt pytest
pytest -q tests/test_plugin.py
ANYSEARCH_LIVE=1 pytest -q tests/test_plugin.py   # 真实 API 端到端
```

## 项目结构

```
anysearch-tool/
├── plugin.json          # SDK 1.0 清单 + 旧版 UI 兼容 meta
├── main.py              # 两个异步工具 handler + ToolSpec 注册
├── requirements.txt
├── README.md
└── tests/test_plugin.py # fake SDK 契约测试 + 可选真实 API 冒烟
```

## 作者

`fengke930712-oss` — 面向 OPC 超级个体创新创业大赛 Track 01 与 QwenPaw 开发大赛插件赛道提交。
