# SCI Radar
GitHub 首发候选，仅含经过筛选的工程源码、发布指针与恢复工具。不直接分发 SCI 数据、病例、原始文献、历史审批记录或派生视图。

唯一生产基线：`MAN-RUN-M002-SPROUT-2-V1`；Store Digest 和 ZIP、Manifest SHA-256 见 `production-lock.json`。M002 已独立收官，此 Git 首发候选仍需独立 Review 与所有者另行批准。

## 从授权 Drive 归档恢复
需要 Python 3.11+、Git、PyYAML。先用已授权 Google 账号下载 [锁定生产 ZIP](https://drive.google.com/file/d/1FnOKAhuFmTmjEIgQhbGXsUgPBafebXYZ/view)，不要在命令或日志里放令牌。
```sh
python -m pip install -r requirements.txt
python tools/restore_production.py /path/to/production.zip --output ../sci-radar-restored
cd ../sci-radar-restored/baseline
python src/knowledge/cli.py audit --scope full
```
恢复目标必须在 Git 工作树之外且事先不存在。工具核对完整 ZIP、Manifest、拟提交的代码和配置以及恢复后的 Store Digest。只克隆时不要直接运行生产 CLI：带案例回归标识的权威审计模块及旧迁移模块只在受限恢复目录内可用。不要把恢复目录或其派生产物提交到 Git。

首发批准后，`main` 与同名生产 Manifest Tag 应指向同一提交。日常工作用 `feature/*`、`ingest/*` 或 `maintenance/*` 分支。GitHub PR Review **不能**代替 SCI Radar K3 对已核验 ChangeSet 内容哈希的审批与事务。
