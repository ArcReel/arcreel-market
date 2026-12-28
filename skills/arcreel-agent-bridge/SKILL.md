---
name: arcreel-agent-bridge
description: ArcReel 客户端与外部 Agent（Claude Code / WorkBuddy）之间的 SKILL.md 互操作桥接。需要经 MCP
  调用 ArcReel 工具、在两侧安装或导出 SKILL.md 技能、配置技能市场源或处理 GitHub raw 代理前缀时使用。
metadata:
  author: local-admin
  version: 1.0.0
  title: ArcReel Agent Bridge
author: local-admin
version: 1.0.0
---

# ArcReel ↔ 外部 Agent 桥接

## 1. 通道与鉴权

- ArcReel 主 API 与 MCP 同进程同端口 `http://127.0.0.1:12410`（FastAPI + uvicorn）。MCP 端点 `/mcp`，Streamable HTTP / SSE 响应，`protocolVersion: 2025-06-18`。
- 调用需当前**会话 MCP Bearer token**。该 token 只从本地会话读取，**不得写入 SKILL.md、市场条目、投稿包或任何会被共享的位置**（导出与投稿均有密钥扫描）。
- Claude Code 侧注册：`claude mcp add --transport http arcreel http://127.0.0.1:12410/mcp --header "Authorization: Bearer <session-token>"`。默认 local scope（仅当前项目可见），全局生效加 `-s user`；移除用 `claude mcp remove arcreel -s local`。
- MCP 共 62 个工具，覆盖项目/分集、原文切分、素材资产、宫格分镜、时间轴、成本、生成任务与记忆。约 17 个标注 `destructiveHint=true`（如 `delete_asset`、`edit_timeline`、`restore_resource_version`、`delete_project_file`），涉及删除或覆盖，调用前先核对目标。
- 从 IDE/Agent 宿主发起的本地请求须绕过注入代理：`curl --noproxy '*' ...`，否则可能走代理拿到 502。

## 2. SKILL.md 格式与目录

- 两侧都是 `<skills-root>/<slug>/SKILL.md` + YAML frontmatter，格式互通。`name`、`description` 必填且为非空字符串；上架市场另需 `metadata.author`、`metadata.version`（可选 `homepage`、`min_app_version`）。
- slug 规则有差异：ArcReel 技能目录 `[a-z0-9][a-z0-9_-]{0,63}`；市场条目 `^[a-z0-9][a-z0-9-]{0,63}$`（无下划线）。
- ArcReel 作用域 `builtin / global / project / unmanaged`：全局根为 `<数据根>/global_skills`，项目根为 `<项目>/.agents/skills`，来源记在 `skills-lock.json`。Claude Code 侧为 `~/.claude/skills/<name>/SKILL.md`。
- **禁止用符号链接或 junction 打通两侧目录**：`lib/agent/skill_files.py` 的 `checked_path` 与 `read_folder` 遇到 link/junction 会抛 `Skill links are not allowed`。正确做法是两份独立副本，或走安装 API / zip 包同步。

## 3. 安装与导出

- 装进 ArcReel（全局）：`POST /api/v1/agent/skills`，body `{"action":"install","scope":"global","content":"<SKILL.md 全文>"}`。项目级改用 `/api/v1/projects/{project_name}/agent-skills` 且 `scope=project`。目标已存在时需 `confirm_overwrite=true`。
- 从包或 GitHub 源安装：先 `POST /api/v1/agent/skills/preview`（Form `source` 或 `file`）取 `digest`，再 `POST /api/v1/agent/skills/install`（Form `selection={"<name>":"<digest>"}`）。包格式为 `.zip` / `.skill`，上限 32 MiB / 4096 文件。
- 导出：`GET /api/v1/agent/skills/{scope}/{name}/export` 返回 zip；导出前执行 `contains_secret` 扫描，含真实凭据会被拒（`skill_export_secret`）。
- 从市场安装条目：`POST /api/v1/market/sources/{source_id}/entries/{slug}/install`。

## 4. 技能市场

- 官方源预置 `ArcReel/arcreel-market` → `https://raw.githubusercontent.com/ArcReel/arcreel-market/HEAD/arcreel-market.json`，服务启动时 seed 且不抓取。
- 添加源：`POST /api/v1/market/sources`，body `{"address":"owner/repo"}`。地址支持 `owner/repo`、`owner/repo@ref`、`https://github.com/owner/repo[/tree/<ref>]`、以 `arcreel-market.json` 结尾的 https 直链；`http://` 一律拒绝。
- 后端共享 `httpx2.AsyncClient`（timeout 5s）不继承 IDE 注入的代理环境变量，直连 `raw.githubusercontent.com` 会超时，表现为 422 `unreachable / request timed out`。用 `PATCH /api/v1/system/config` 设 `market_github_proxy_prefix`；该前缀由 `with_proxy_prefix` 拼成 `<prefix>/<完整 raw URL>`，**仅对 raw.githubusercontent.com 生效**，且不允许账密、查询参数或片段。
- 刷新 `POST /api/v1/market/sources/{id}/refresh`；条目 `GET /api/v1/market/entries`。
- 官方市场是 GitHub 模板仓；`CONTRIBUTING.md` 是投稿规范，`README.md` 才是配置说明。仓库无 `.claude-plugin/marketplace.json`，**不能**当作 Claude Code 插件市场直接 `claude plugin marketplace add`。

## 5. 合规约束

- 条目内容任何变更都必须递增版本号；市场不收真实 API Key、Token、私钥、Cookie，不收混淆脚本，不收指向第三方中转/代理/转售站的端点。
- 含 `scripts/` 的技能须源码可读、无隐蔽外联回传、在 `SKILL.md` 说明脚本用途/输入输出/外部依赖，并逐文件审查。
