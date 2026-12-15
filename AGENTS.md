# SCI Radar 协作规则
- O001.1（`MAN-RUN-O001-1-CREST-TEMPORAL-V1`）是当前权威生产，入口为 `production-lock.json`、`PRODUCTION_MANIFEST.yaml`、`tools/restore_production.py`。`knowledge/` 只是经审阅的安全只读投影，不是 Store。
- Git 仅分发已审阅源码、生产指针及批准的安全投影。权威 Store、审批回执、历史运行、患者相关材料和受限研究原件仅在授权 Drive 或 Git 外的恢复目录使用。不要强制暂存受保护目录；仅允许按经审阅的哈希白名单暂存安全投影文件。
- main 仅接收独立验收及所有者明确批准的候选内容。首发历史 Tag `MAN-RUN-M002-SPROUT-2-V1` 与原 Commit 不变。工作分支通过独立评审。
- PR 审批不是 K3 审批。知识变更须在授权环境核对生产基线，对精确的 ChangeSet 哈希执行 K3 validate → approve → commit，再做审计和 K4；不要直接编辑 Store 或用 Git 合并代替事务。
- 不凭工程验收升级医学证据，也不要在日志、PR 或 Git 历史中放置患者信息、凭证、私密排除清单或受限来源。
