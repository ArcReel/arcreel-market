# 投稿指南 / Contributing

[中文](#中文) · [English](#english)

## 中文

### 投稿流程

#### 创作技能（`skills/<slug>/`）

1. 在 ArcReel 中编写并实测你的技能，确认 `SKILL.md` 的 YAML frontmatter 写清 `name`、`description` 及 `metadata.author`、`metadata.version`（可选 `homepage`、`min_app_version`）。
2. 在技能列表点击「分享到官方市场」完成本地预检：可直接通过官方服务代提 PR，或点击「下载投稿 ZIP 包」导出规范目录。
3. 手工提 PR 时，Fork 本仓库并将技能文件放入 `skills/<slug>/`（必须包含 `SKILL.md`，可选 `icon.png` / `icon.webp` / `icon.svg`、`references/`、`scripts/` 等）。slug 须满足 `^[a-z0-9][a-z0-9-]{0,63}$`，且不能与已有技能重名。
4. 提 PR，填写 PR 模板并保持「投稿来源」为「手工 / manual」。**不要手改 `arcreel-market.json`**：合入后由 bot 重生成。

#### 调用端点（`endpoints/<slug>/`）

1. 在 ArcReel 的「供应商与模型 → 自定义端点」里写好定义，并用真实供应商跑通一次生成。
2. 点「导出」得到定义文件，确认 `meta` 里的 `name`、`author`、`version` 正确，按需补 `description`、`homepage`、`min_app_version`。
3. Fork 本仓库，把文件放到 `endpoints/<slug>/definition.json`（可选放正方形 `icon.png` / `icon.webp` / `icon.svg`，不超过 64 KB）。slug 规则同上。
4. 提 PR，填写 PR 模板并保持「投稿来源」为「手工 / manual」。**不要手改 `arcreel-market.json`**：合入后由 bot 重生成。

CI 会校验目录、slug、图标、密钥扫描、技能/端点定义本身，以及由改动生成的索引。CI 通过后，维护者按下面的内容与脚本审核准则审核。

### 从 ArcReel 客户端一键提交

不想 fork 和手写 PR 时，可以在 ArcReel 的技能列表或「自定义端点」列表中点击「分享到官方市场」。客户端先在本地预检，通过后由官方服务代你向本仓开 PR，不需要 GitHub 账号，可选填 GitHub 用户名以便在 PR 里 @ 你。之后在全局设置「技能市场 → 我的投稿」中查看审核中、已采纳或已拒绝状态。

- 内容准则与版本号递增规则与手工投稿完全相同，一次提交对应一个条目。
- 技能一键直投受单次请求上限约束（最多 64 个文件、原始总大小不超过 3 MiB）；超出上限的技能请使用「下载投稿 ZIP 包」后手工提 PR。
- 从同一 ArcReel 实例再次提交同一类型和 slug 时，如果上一份 PR 还在审核，新内容会更新到那个 PR 上（并删除旧提交中已移除的文件），不会另开 PR。PR 合并或关闭后再提交则会开新 PR。
- 合并即采纳，关闭即拒绝；拒绝理由见 PR 评论。

### 机器人 PR 的审核

客户端提交的 PR 由机器人开出，可以这样识别：

- 分支名形如 `submission/<slug>-<随机串>`。
- 标题形如 `[endpoint] <slug>` 或 `[skill] <slug>`。
- 正文以 `<!-- arcreel-hub-submission -->` 开头：
  - 端点 PR 列出 slug、名称、版本、`auth` 原文、`submit.url` 与 `poll.url`。
  - 技能 PR 列出 slug、名称、版本、作者、描述、文件清单及包含脚本文件的提示。

审核口径：

- CI 与手工投稿完全相同，必须通过；机器人 PR 与手工 PR 一样由维护者合并。
- 内容按下方[内容准则](#内容准则)审核，**不接受的内容同手工投稿**。
- 提交者建议的 slug 在合并前可以调整。
- 带 `conflict` 标签的 PR 表示这个 slug 可能与别人撞车：slug 已在本源中但最近一次已合并的客户端提交来自其他实例（或没有客户端提交记录），或另一实例正在提交同名条目。标签不代表拒绝，维护者应先核对作者与更新归属：同作者更新按准则审核，不同作者请改名重提。
- 下架仍按下方流程，用 PR 删除目录。

### PR 粒度

- 新增条目：一个 PR 只加一条。
- 更新已有条目：一个 PR 可以改多条。

### 内容准则

#### 通用准则

1. **不收**与已有条目同作者、同名的重复条目；改进已有条目请直接更新原目录。
2. **不收**与 ArcReel 随版内置技能或内置端点重复的定义。
3. **不收**以推广商业服务为主要目的的投稿。这类合作请联系 support@arc-reel.com。
4. **不收**包含真实 API Key、Token、私钥、Cookie 或其他个人凭据的内容。
5. 条目内容有任何变更，都**必须递增版本号**（端点为 `meta.version`，技能为 `SKILL.md` 的 `metadata.version`）。ArcReel 按版本号判断已安装条目是否可更新。

#### 创作技能附加准则与脚本审核要求

1. **收**清晰、可复用的视频创作、分镜、提示词、审校、工作流或工具辅助技能。
2. **不收**意图绕过权限、窃取凭据、静默外传用户项目/密钥或含混淆不可读代码的技能。
3. **脚本审核要求**：包含 `scripts/` 或任意可执行脚本的技能必须保持源码可读、无硬编码外联数据回传、无破坏性默认操作，并在 `SKILL.md` 中说明脚本用途、输入输出与所需外部依赖；维护者将逐文件审查全部脚本后方可合并。

#### 调用端点附加准则

1. **收**供应商官方 API：`meta.hints.base_url` 是供应商自有域名或其公有云官方入口。
2. **收**通用或开源网关协议：`meta.hints.base_url` 留空或写示例地址。
3. **不收**指向具体第三方中转站、代理或转售站点的端点。

### 下架

提 PR 删除 `skills/<slug>/` 或 `endpoints/<slug>/` 整个目录，合入后 bot 重生成索引，条目即从市场消失。已安装用户会看到该条目「市场中不可用」，本地副本不受影响。下架不留痕，slug 之后可被复用。

---

## English

### Process

#### Skills (`skills/<slug>/`)

1. Write and test your skill in ArcReel. Make sure `SKILL.md` YAML frontmatter defines `name`, `description`, `metadata.author`, and `metadata.version` (plus optional `homepage` and `min_app_version`).
2. Choose **Share to official market** on the skill to run local preflight checks. You can submit directly through the official service or download the submission ZIP package.
3. For manual pull requests, fork this repository and place the skill files under `skills/<slug>/` (`SKILL.md` is required; optional `icon.png` / `icon.webp` / `icon.svg`, `references/`, `scripts/`, etc.). The slug must match `^[a-z0-9][a-z0-9-]{0,63}$` and must not collide with an existing skill.
4. Open a pull request, fill in the template, and keep the submission source as `manual`. **Do not edit `arcreel-market.json`**: the bot regenerates it after merge.

#### Endpoints (`endpoints/<slug>/`)

1. Write the definition under **Providers & Models → Custom Endpoints** in ArcReel and complete at least one real generation with the provider.
2. Click **Export** to save the definition file. Check `name`, `author`, and `version` in `meta`, and add `description`, `homepage`, or `min_app_version` as needed.
3. Fork this repository and put the file at `endpoints/<slug>/definition.json` (optionally add a square `icon.png` / `icon.webp` / `icon.svg`, at most 64 KB). Slug rules are the same as above.
4. Open a pull request, fill in the template, and keep the submission source as `manual`. **Do not edit `arcreel-market.json`**: the bot regenerates it after merge.

CI validates directory layout, slug, icon, secret scanning, the skill or endpoint definition, and the generated index. Once CI passes, maintainers review against the content and script guidelines below.

### One-click submission from the ArcReel client

Choose **Share to official market** on a skill or endpoint in ArcReel to submit without forking. The client runs local preflight checks, then the official service opens a pull request on your behalf. No GitHub account is needed; you may enter a GitHub username to be @-mentioned. Track review status under **Skill Market → My Submissions**.

- Content guidelines and version-bump rules are identical to manual submissions. One submission covers one entry.
- Direct client skill submissions are capped at 64 files and 3 MiB total raw size. For larger skills, download the submission ZIP package and open a manual pull request.
- Submitting the same type and slug from the same ArcReel instance while the previous pull request is still open updates that pull request (including removing deleted files). After merge or close, a new submission opens a new pull request.
- Merged means accepted; closed means rejected. Rejection reasons are posted in pull request comments.

### Reviewing bot pull requests

Client pull requests are opened by a bot and identified by:

- a branch named `submission/<slug>-<random suffix>`;
- a title formatted as `[endpoint] <slug>` or `[skill] <slug>`;
- a body starting with `<!-- arcreel-hub-submission -->`:
  - endpoint PRs list slug, name, version, raw `auth`, `submit.url`, and `poll.url`;
  - skill PRs list slug, name, version, author, description, file inventory, and a notice if scripts are included.

Review policy:

- CI is identical to manual submissions and must pass. Maintainers merge bot pull requests the same way as manual ones.
- Review against the [content guidelines](#content-guidelines) below; **what is not accepted is the same as for manual submissions**.
- The proposed slug may be adjusted before merge.
- A `conflict` label means the slug may collide with another author or instance. It is not an automatic rejection: maintainers verify authorship first, accept updates from the same author, and ask different authors to rename and resubmit.
- Removal follows the process below: open a pull request deleting the directory.

### Pull request scope

- New entries: one entry per pull request.
- Updates to existing entries: any number per pull request.

### Content guidelines

#### General

1. **Not accepted**: duplicates of an existing entry with the same author and name. Update the existing entry instead.
2. **Not accepted**: definitions or skills that duplicate ones built into ArcReel.
3. **Not accepted**: submissions whose main purpose is to promote a commercial service. For partnerships, contact support@arc-reel.com.
4. **Not accepted**: real API keys, tokens, private keys, cookies, or personal credentials.
5. Any change to an entry **must bump its version** (`meta.version` for endpoints, `SKILL.md` `metadata.version` for skills). ArcReel compares versions to detect updates.

#### Skills and script review requirements

1. **Accepted**: clear, reusable skills for video creation, storyboarding, prompting, review, workflows, or tooling.
2. **Not accepted**: skills that attempt to bypass permissions, exfiltrate credentials or project data, or include obfuscated code.
3. **Script review requirements**: skills containing `scripts/` or any executable script must ship readable source code, avoid hidden network exfiltration or destructive defaults, and document script purpose, inputs/outputs, and external dependencies in `SKILL.md`. Maintainers review every script file before merging.

#### Endpoints

1. **Accepted**: official provider APIs where `meta.hints.base_url` is the provider's own domain or official public cloud endpoint.
2. **Accepted**: generic or open-source gateway protocols where `meta.hints.base_url` is empty or an example address.
3. **Not accepted**: endpoints pointing at a specific third-party relay, proxy, or reseller site.

### Removal

Open a pull request deleting the entire `skills/<slug>/` or `endpoints/<slug>/` directory. After merge the bot regenerates the index and removes the entry from the market. Existing users see it as unavailable in the market while their local copy remains intact. Removals leave no record and the slug may be reused later.
