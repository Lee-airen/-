# P1-4 连续性评测操作说明

从 backend 目录运行。使用安装项目依赖的 Python 环境。默认离线，每个标签只写一次。所有采样与题面放在 Git 忽略的 acceptance/p1 下，不要强行加入版本库。

```powershell
python -m acceptance.p1_continuity --tag dry_run
python -m acceptance.p1_report dry_run --out dry_review
python -m unittest discover -s tests
```

离线回复固定，仅验证流程。经授权的合成采样才加 --live，调用现用 DeepSeek API 并产生费用。--workers 取 1 至 4，默认串行。脚本使用临时目录，禁用 Mem0 与外部工具，固定关系分类结果，同步完成候选记忆补记。每种关系两条流式、一条普通。第二天重建引擎，第四天仍保留近期历史。检查长期记忆时应单看 before.memories 与 selected。问候前缀、重写和兜底由 test_chat_engine.py 单独覆盖。

候选版完成并获得同口径样本后，可按以下方式生成对照题。

```powershell
python -m acceptance.p1_report baseline_v2 --compare candidate_v1 --out comparison_v1
```

报告工具校验输入、时间、模式和初始关系。传输失败、空回复和样本缺失会中止生成。summary.md 是检查统计。只给评审人 blind.md，保留 key.json 到评分锁定之后。单版只有逐维评分，双版每题独立打乱左右，整条轨迹保持同一顺序。四组分支拆为八题，每题只比较同一条件下的两版回复。分支只有一轮，无法判断的维度填 NA。AI 与真人意见分别记录，不相加。

本地 holdout-v1.json 三条轨迹沿用开发轨迹的七个时间点，按文件顺序分别对应暗恋、朋友和恋爱。定版前不参与运行和调参。P1-3 修复并发后移除 test_concurrent_poll_sends_once 的 expectedFailure 标记，再以单次发送为通过条件。
