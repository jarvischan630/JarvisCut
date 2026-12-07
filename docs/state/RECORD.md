# RECORD · 收流封段与商品卡

- 归属：app/capture.py、app/capture_worker.py、tools/watch_edge_cards.ps1
- 分支：main
- head：c5fd212
- 更新于：2026-12-07
- 做到哪：录制默认写入 JarvisWorkbench/data/sessions，场次控制文件和分段随原场次保存。新场次允许填写自动封段分钟数，留空使用系统设置（默认 30 分钟）。分段通过完整解码校验后写 ready.json 并进队列。独立 Edge 商品卡监控写 cards.jsonl，runtime/STOP 正常封存尾段。
- 下一步：用 12 月 7 日秦磊场的封存与转写结果核对有效商品卡覆盖，并继续验证断流重连。
- 阻塞：抓卡片要求开播页可见且当前商品卡可读取。
- 受影响：CORE（场次目录契约）、LIB（卡片证据）
