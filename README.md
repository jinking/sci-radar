# SCI Radar

当前源码含待发布的工程整改。默认 bootstrap 校验开发源码清单并恢复锁定的生产归档。若要在隔离目录测试整改源码，参见 [开发验证](docs/development-remediation.md)。合并工程代码不会修改生产 Store 或批准知识变更。
本版本在私有仓库内保存完整生产归档。授权人员可从全新克隆恢复 1,700 条记录，无需 Google Drive、ChatGPT 或历史会话。仓库读权限覆盖原始资料、病例和审批记录。不要公开、转发或授予未经授权的 Agent。

## 快速开始
使用 Python 3.11+ 和安装了 PyYAML 的虚拟环境。在仓库根目录运行以下命令。依赖安装需要包源或本地缓存，恢复和审计不联网。

```sh
python -m pip install -r requirements.txt
python -B tools/bootstrap.py --output ../sci-radar-restored
cd ../sci-radar-restored/baseline
python -B src/knowledge/cli.py audit --scope full
```

输出目录必须是仓库外的新路径。省略 --output 时使用仓库同级的「仓库目录名-production」。已存在的目录不会被覆盖。日常工作进入恢复后的 baseline/，从 store/、wiki/ 和 indexes/ 查询。日志位于恢复目录的 logs/，原始证据在 baseline/snapshots/。仓库根部 knowledge/ 保留 M003 历史阅读投影，不包含最新增量。

## 验收
- Manifest 为 MAN-RUN-STRATEGY-COMBINATION-PILOT-V1，Store Digest 为 6215fff3f1fe1159b1000404b7157281938c4a648bb7ed2197cdab804f1383b9。
- 72 Entity、169 Study、13 Case、481 Evidence、581 Fact、274 Relation、103 Event、7 Conflict。全量审计须通过 11/11。
- production/part-* 按编号拼接即原始 ZIP。校验分片、整包 SHA-256、清单、源代码、配置、Store、快照及 K4。不要在 Git 中展开生产目录。完整快照合计约 15 MB，每次新版本必须重新生成生产归档和锁文件并独立复验。
- 恢复不会提交或发布新事务。知识更新遵守 AGENTS.md。历史 M003 恢复流程保留在提交 418636599e6b87ab6ef381d89538389e265213d0，历史档案不在本次迁移范围。

第二轮工程整改的隔离验证、证据包格式和限制见 [开发整改说明](docs/development-remediation.md)。生产锁和归档保持原样。
