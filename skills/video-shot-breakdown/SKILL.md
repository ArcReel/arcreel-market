---
name: video-shot-breakdown
icon: film
description: 用本地脚本测量参考视频的镜头切点、转场、每镜时长、运动强度与音轨对白分布，生成带编号的联系表，并输出结构化拉片报告或去 IP 的分集节奏骨架。用户提供本地参考视频要求拉片、拆镜、扒节奏或提取分镜结构时触发；审看项目内已生成的单条短片仍用内置 inspect_media。
metadata:
  title: 参考视频拉片拆镜
  author: ArcReel
  version: 1.0.0
---

# 参考视频拉片拆镜

把客观边界测量交给本地脚本，把景别、运镜、叙事职责与节奏归纳留给看图判断。所有时间码与镜头时长以脚本测得的数据为准，不凭记忆或肉眼估算切点。

## 脚本说明与运行依赖

包内脚本 `scripts/shot_breakdown.py` 为可读的独立 Python 3 命令行工具，无任何联网请求，并通过 `ffmpeg -protocol_whitelist file` 仅读取本地媒体文件。

- **输入与输出**：输入本地视频路径与可选 `.srt` / `.vtt` 字幕文件；在 `-o <out_dir>` 指定目录下写出 `shots.json`（镜头时间轴、转场类型、边缘裁剪后的像素运动中位数、有效发声占比、字幕对齐与人工标注槽位）、`track.json`（逐帧时刻与运动曲线缓存，供重切秒级重算）、`sheets/sheet_*.jpg` 与 `sheets/index.json`（带编号联系表及坐标映射），以及按需抽取的 `frames/frame_*.jpg`。
- **外部依赖**：Python 3.9+ 标准库与 `ffmpeg`（按 `--ffmpeg`、`FFMPEG_BINARY`、系统 `PATH`、`imageio_ffmpeg` 顺序自动查找，无需 `ffprobe`）。环境装有 `numpy` 与 `Pillow` 时自动启用向量化检测与排版标注，缺失时自动回退到纯标准库与 `ffmpeg tile`。

## 操作流程

### 1. 测量切点并生成联系表

在工作区的临时目录运行 `analyze` 与 `sheets`（将 `<skill_dir>` 替换为本技能包实际目录）：

```bash
python3 "<skill_dir>/scripts/shot_breakdown.py" analyze "<video_path>" -o "<out_dir>"
python3 "<skill_dir>/scripts/shot_breakdown.py" sheets "<out_dir>/shots.json" --mode ab
```

- 有外部字幕时在 `analyze` 追加 `--srt "<subtitle_path>"`。
- 默认 `--ignore-bottom 0.20` 在切点打分时裁去画面底部 20% 的烧录字幕带；仅当关键动作贴近底边且无烧录字幕时传 `--ignore-bottom 0`。
- `--mode ab` 为每镜抽取 15% 入点帧（`A`）与 85% 出点帧（`B`），用于比对推拉摇移与主体位移；超过 60 镜且仅需快速摸排宏观节奏时可改用 `--mode mid`。

### 2. 逐表看图并修正边界

结合 `<out_dir>/sheets/index.json` 逐张阅读全部联系表图片，不得只看文本摘要跳过看图。

- 同一镜的 `A` 与 `B` 分属两个时空或机位（常见于慢叠化或极暗转场漏切）时，用 `frame` 抽帧确认分界时刻后执行切分。
- 相邻两镜画面连续、机位与主体无跳变（常见于剧烈闪光或大面积遮挡误切）时，合并该切点。
- 烧录字幕字号过小或转场细节看不清时，按时刻抽取原分辨率单帧：

```bash
python3 "<skill_dir>/scripts/shot_breakdown.py" frame "<video_path>" --at 12.40,12.80 -o "<out_dir>/frames"
python3 "<skill_dir>/scripts/shot_breakdown.py" recut "<out_dir>/shots.json" --split 12.60 --merge 24.10
```

执行 `recut` 后重新运行 `sheets`，确保联系表编号与 `shots.json` 一致。

### 3. 回填镜头标注并运行校验闸门

按 [`references/taxonomy-and-templates.md`](references/taxonomy-and-templates.md) 的受控词表，为 `shots.json` 中每个镜头写入 `size`、`camera`、`role`、`rhythm`、`visual` 与 `dialogue`（不要改动脚本测得的 `start`、`end`、`duration`、`start_frame`、`end_frame` 与 `motion_median`）：

- **运镜与运动强度互证**：标注移动运镜（`push-in`、`pull-out`、`pan`、`tilt`、`track`、`orbit`、`whip-pan`）前，先核对 `A`/`B` 构图位移与 `motion_median`。`motion_median < 1.5` 代表画面主体像素近乎静止，除非 `A`/`B` 明确呈现极慢推拉，否则标为 `static`。
- **对白诚实原则**：仅写入 `.srt`/`.vtt` 或画面清晰可读的烧录字幕原词；`audio_active_ratio > 0.2` 但无文字依据时，`dialogue` 留空并在报告中注明「有发声活动，原词未核实」，不猜测台词。

回填完成后执行确定性校验，直至退出码为 `0`（零错误）：

```bash
python3 "<skill_dir>/scripts/shot_breakdown.py" validate "<out_dir>/shots.json"
```

### 4. 输出交付物

按用户诉求选择 [`references/taxonomy-and-templates.md`](references/taxonomy-and-templates.md) 中的对应模板输出（用户同时需要分析与复刻节奏时可一并交付）：

- **结构化拉片报告**：给出总时长、镜头数、平均/中位/P90 镜长、每分钟切镜率、前 3 秒抓手、景别与运镜分布、声画错位（J-cut / L-cut）与逐镜表。每项结论锚定具体镜号与测量时间码。
- **去 IP 可复用分集节奏骨架**：剥离原片角色名、专有场景、台词原文与受版权保护的剧情设定，只保留节拍区间、目标镜长、景别递进、运镜能量曲线与悬念/转折落点，可直接交给 ArcReel 的 `generate-script` 流程套入新故事。
