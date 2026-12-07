# 架构 · 代码 ↔ 模块 ↔ 文档

```
Electron 外壳 (electron/main.js)
  └─ 拉起一个 Python 进程（uvicorn app.api:app，回环地址，自动选端口）
       ├─ app/api.py          路由 + 内存任务队列（转写/分析/导出）
       ├─ app/capture.py      场次、开录/停录、封讲段扫描   ← capture_worker.py 跑在 Youtube-Partner .venv
       ├─ app/asr.py          转写编排                      ← asr_worker.py 跑在 听写工坊 runtime
       ├─ app/windows.py      会话时间轴 / 10 分钟窗 / 话题块 / 覆盖率
       ├─ app/cards.py        商品卡投影（UI Automation 采样 → 窗口内事件）
       ├─ app/classify.py     归款与取舍（b.ai 模型优先，规则兜底）
       ├─ app/library.py      款库 / 未采用库 / 索引 / 账本
       ├─ app/render.py       逐镜 1.2×、烧字幕、混音、核验、.motion
       └─ app/music.py        原创配乐与人声闪避
```

## 数据流

```
直播流 ──(capture_worker: liveclip.monitor)──► sessions/<场次>/media/*/part_*.mp4
                                              └► sessions/<场次>/cards.jsonl

part_*.mp4 ──(asr_worker)──► WORK/<场次>/asr/<段>/aligned.json
aligned.json + cards.jsonl ──(windows + classify)──► 10 分钟窗的块判定
块判定 ──(library)──► LIBRARY/styles/<SKU>/<日期>/{takes,drops,pending}
                    └► LIBRARY/idle/<日期>/<分型>/
                    └► LIBRARY/sessions/<场次>/ledger/
takes ──(render)──► LIBRARY/exports/<日期>/<款> 直播商业版.mp4 (+ .motion + .receipt.json)
```

## 目录约定

| 位置 | 内容 | 生命周期 |
|---|---|---|
| `%JARVIS_RECORDINGS%`（默认 `<仓库>\data\sessions`） | 场次：录像、卡片、日志、worker 状态 | 只增不删 |
| `%JARVIS_WORK%`（默认 `<仓库>\data\work`） | 转写产物、片段缓存、渲染临时、任务回执 | 可重建 |
| `%JARVIS_LIBRARY%`（默认 `D:\JarvisLibrary`） | 款库、未采用库、账本、成片 | 长期资产 |
| `logs/` | 外壳与后端日志 | 可清理 |

## 关键契约

- `ready.json`：只有 `full_decode_check == "passed"` 的 MP4 才入队。
- `aligned.json`：`sentences[]`（id/start/end/text/word_start/word_end）+ `words[]`（text/start/end）。
- 记录：`{id, kind, sku, date, session_id, window_id, seg_id, source, in_s, out_s, local_in, local_out, sentences[], by}`。
- 索引：`LIBRARY/index.jsonl` append-only，一行一条记录摘要；改判追加新行并指向 `supersedes`。
- 导出回执：`*.receipt.json`，含 `checks`（分辨率/帧数/音画时长）与 `verified_at`。

## 边界

- 不改 ADu Director 的安装目录与热更新；只通过 `.motion` 和（后续）`adu-motion` CLI 互操作。
- 不复制第三方闭源代码；`motion-studio` 若引入，保留 MIT 声明。

