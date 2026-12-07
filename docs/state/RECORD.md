# RECORD · 收流封段与商品卡

- 归属：app/capture.py、app/capture_worker.py、tools/watch_edge_cards.ps1
- 分支：main
- head：c5fd212
- 更新于：2026-12-07
- 做到哪：复用 Youtube-Partner 的 liveclip.monitor 收流；每 30 分钟封段并做完整解码校验；ready.json 收据进队列；商品卡用 UI Automation 读独立 Edge 窗口，2 秒一次写 cards.jsonl；停录用 runtime/STOP 让尾段正常封存。
- 下一步：用已封存场次的转写结果核对有效商品卡覆盖，并继续验证断流重连。
- 阻塞：抓卡片要求开播页可见且当前商品卡可读取。
- 受影响：CORE（场次目录契约）、LIB（卡片证据）
