# V1 手选短片验收

用以下命令验收只用勾选的同款短片。流程使用工作台 HTTP 路由与 FFmpeg，定剪响应在本机回放，不调用外部模型。不代替 Electron 界面手测。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m unittest discover -s tests -q
python tools/state.py check
node --check app/static/app.js
python verification/v1-selected/run.py
```

请准备 FFmpeg、ffprobe 及 FastAPI TestClient 所需的 `httpx`。可通过 `JARVIS_FFMPEG`、`JARVIS_FFPROBE` 指明工具。夹具及临时档案在 `verification/v1-selected/run-*/` 内，这些目录不提交。

门禁检查同场同款范围、30–42 秒范围、整片解码、字幕边界、成片及 `.motion` 回执、已用/未用原声，并核对时长不足、过长、无主播原声和不支持逐字锚点均不产生成片回执。合成相邻句用独立音频标记验证原声边界。

可额外用 `--real-fixture <local.json>` 在本机复核已有封段。清单含 `scene`、`sku`、`parts`（每段 `id`、`source`、`srt`、`duration`，可附 `sealed_segment_id`、`offset`、`indices`）、`shots`（`[role, part_id, [零基原句编号...]]`）和可选 `extra_checked`。素材、字幕、回执和本机清单不提交。

本测试不评价在线模型的自主选句，也不测量直播开始至首片的时长。