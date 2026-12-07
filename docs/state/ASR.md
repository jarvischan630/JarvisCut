# ASR · 逐句转写与对齐

- 归属：app/asr.py、app/asr_worker.py
- 分支：main
- head：5e04a90
- 更新于：2026-12-07
- 做到哪：在听写工坊环境里跑 ASR + 强制对齐，产出 aligned.json（逐句 + 逐字）、audio.wav、source.json；串行、失败可见、状态落盘。
- 下一步：真实分段转写计时常量记录；显存不足时的降级路径；半段失败的重试。
- 阻塞：依赖本机听写工坊模型与显存。
- 受影响：CORE（窗口依赖 aligned.json）
