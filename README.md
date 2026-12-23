# ArcReel 官方市场源

[English](README.en.md)

这是 [ArcReel](https://github.com/ArcReel/ArcReel) 的官方**市场源**：一个存放可安装条目的 GitHub 仓库。当前支持两类条目：

- **创作技能（`skills/`）**：供内嵌 Agent 与外部 Agent 使用的技能目录（包含 `SKILL.md` 及可选参考资料、脚本与图标）。
- **调用端点（`endpoints/`）**：自定义声明式或 ComfyUI 调用端点的定义文件。

ArcReel 预置了本市场源，在全局设置的「技能市场」中即可浏览和安装。

本仓库同时是 GitHub 模板仓：fork 或 **Use this template** 之后，即可得到一个合规的第三方市场源。

本仓库不包含 ArcReel 随版内置的创作技能与调用端点。内置标识与市场条目的 slug 是两套独立命名。

## 浏览与安装

1. 打开 ArcReel 全局设置的「技能市场」，官方市场源已预置并启用。
2. 浏览「创作技能」或「调用端点」：
   - **创作技能**：安装前先逐文件检查 `SKILL.md`、参考资料与脚本，确认来源可信后再安装到全局或当前项目。
   - **调用端点**：安装前先检查 `auth` 节原文、凭证发往的 `submit.url` / `poll.url`（或 ComfyUI workflow 摘要）及 `hints`，确认无误再安装。
3. 上游发布新版本后，已安装条目会显示「可更新」。

市场里的端点定义只描述接口调用方式，不带任何凭证；技能也不得包含真实密钥或个人凭据。

## 仓库结构

```text
arcreel-market.json              # 索引，由 CI 从 endpoints/ 与 skills/ 生成，不要手改
skills/
  <slug>/
    SKILL.md                     # 技能说明与 YAML frontmatter 元数据
    icon.png                     # 可选：PNG / WebP / SVG，正方形，不超过 64 KB
    references/                  # 可选：参考资料
    scripts/                     # 可选：辅助脚本（审核时会逐文件审查）
endpoints/
  <slug>/
    definition.json              # 定义文件，条目元数据写在它的 meta 里
    icon.png                     # 可选：PNG / WebP / SVG，正方形，不超过 64 KB
```

- 目录名就是 slug，规则 `^[a-z0-9][a-z0-9-]{0,63}$`，在各自条目类型内唯一。
- 索引条目由 CI 自动从 `SKILL.md` frontmatter 或 `definition.json` 的 `meta` 生成，不要手改 `arcreel-market.json`。
- 可通过 `min_app_version` 声明运行该条目所需的最低 ArcReel 版本。

`skills/<slug>/SKILL.md` 示例 frontmatter：

```yaml
---
name: example-storyboarding
description: 面向多镜对话场景的分镜与镜头连贯性技能
metadata:
  author: your-github-name
  version: 1.0.0
  homepage: https://github.com/your-github-name/example-storyboarding
  min_app_version: 1.0.0
---
```

`endpoints/<slug>/definition.json` 示例片段：

```json
{
  "kind": "declarative",
  "schema_version": "1.1.0",
  "meta": {
    "name": "Example Video Gateway",
    "author": "your-github-name",
    "version": "1.0.0",
    "description": "Example definition for an OpenAI-style video generation gateway.",
    "homepage": "https://github.com/your-github-name/example-video-gateway",
    "hints": {
      "base_url": "https://api.example.com",
      "suggested_models": [{ "id": "example-video-1" }]
    }
  },
  "auth": { "headers": { "Authorization": "Bearer {{ api_key }}" } },
  "submit": {
    "method": "POST",
    "url": "{{ base_url }}/v1/videos",
    "body": { "model": "{{ model }}", "prompt": "{{ prompt }}", "duration": "{{ duration }}" },
    "extract": { "task_id": ["$.id"], "error": ["$.error.message"] }
  },
  "poll": {
    "method": "GET",
    "url": "{{ base_url }}/v1/videos/{{ task_id }}",
    "extract": { "status": ["$.status"], "video_url": ["$.video_url"], "error": ["$.error.message"] }
  }
}
```

实际投稿时不必手写目录结构：在 ArcReel 的技能列表或「供应商与模型 → 自定义端点」中完成调试后，可直接一键分享到官方市场，或导出投稿包后向本仓库提 PR。

## 投稿

在 ArcReel 中点击对应技能或端点的「分享到官方市场」，即可由官方服务代为开 PR；也可以下载投稿包后自行向本仓库提 PR。完整流程、内容准则、脚本审核要求与下架方式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开自己的市场源

1. Fork 本仓库，或点 **Use this template** 新建仓库。
2. 在新仓库的 **Settings → Actions** 里启用 workflow（fork 默认不运行 workflow）。
3. 增删 `skills/<slug>/` 或 `endpoints/<slug>/` 后 push 到默认分支，bot 会自动重生成 `arcreel-market.json` 并提交。默认分支不叫 `main` 时，把 `.github/workflows/publish-index.yml` 里的分支名改掉。默认分支没有开启保护时无需任何配置；开启了保护时见下方「进阶」。
4. 在 ArcReel 全局设置「技能市场 → 设置」添加市场源，地址填 `owner/repo`。

校验与索引发布 workflow 只负责调用 ArcReel 主仓的可复用工作流，校验与生成规则由主仓维护，随主仓更新，你无需维护。

### 不用 CI

可以关掉 Actions，手写仓根的 `arcreel-market.json`。空索引长这样：

```json
{
  "schema_version": "1.1.0",
  "name": "my-market",
  "entries": []
}
```

也可以不用 GitHub：任意以 `arcreel-market.json` 结尾的 `https://` 直链都能作为市场源地址，条目路径相对索引所在目录解析。

### 进阶

在 ArcReel 源码目录执行 `uv run python -m arcreel_market_core.market.cli check <市场源目录>`，可以在本地跑与 CI 相同的全部校验；`generate <市场源目录>` 则在本地重生成索引。

默认分支受保护时（官方仓即如此），bot 需要用 GitHub App 令牌推送索引：准备一个 GitHub App，装到你的仓库并在 ruleset 里把它列为 bypass actor，再在仓库 secrets 里添加 `MARKET_APP_CLIENT_ID`（App 的 client id）与 `MARKET_APP_PRIVATE_KEY`（App 的 private key）。`publish-index.yml` 已映射这两个 secrets：两者齐备时以 `<app-slug>[bot]` 身份推送；未配置时改用 `GITHUB_TOKEN`、以 `github-actions[bot]` 身份推送，这要求默认分支允许它直接推送。

## 许可证

[MIT](LICENSE)
