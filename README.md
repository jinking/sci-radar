# SCI Radar

本仓库包含经审阅的工程代码及 `knowledge/` 安全阅读层。当前权威版本是 **O001.1**：`MAN-RUN-O001-1-CREST-TEMPORAL-V1`，Store Digest `548e6baa34efb93c197bf32c0669a2871b4f84628be2d460ec88b44369d5af42`。

- [安全知识目录](knowledge/README.md)及其 [发布 Manifest](knowledge/manifest.yaml) 是来自 O001.1 的只读安全投影，不是可用来替代 Store 的生产库，不含受限病例、原始资料、内部审核稿及历史审批。
- `production-lock.json` 和 `PRODUCTION_MANIFEST.yaml` 锁定 O001.1 的完整权威归档。知识投影发布版本和权威 Store 的版本是两回事。
- 历史 M002 首发 Tag `MAN-RUN-M002-SPROUT-2-V1` 仍指向 `b1c4cb02089e6921c2ed58f06073a65d8334240c`；它不是当前生产入口，也不随 main 移动。

## 从授权 Drive 归档恢复 O001.1

需要 Python 3.11+、Git、PyYAML。用有权限的 Google 账号下载 [O001.1 锁定生产 ZIP](https://drive.google.com/file/d/1f7YY1-uke0KDWv1xz4VX1DztEzgVISSO/view)。该链接不包含登录凭证；不要在命令、配置或日志内放令牌。

```sh
python -m pip install -r requirements.txt
python tools/restore_production.py /path/to/O001.1-production.zip --output ../sci-radar-o0011-restored
```

恢复目标必须位于 Git 工作树外、事先不存在。入口校验 ZIP 和 Manifest 的 SHA-256、共享代码和配置、独立复算 Store Digest，并在隔离临时目录运行 11 项全量审计；全部通过才交付恢复目录，ZIP 内历史伴随文件也会一并恢复。如需再审计，可在输出目录的 `baseline/` 下运行 `python -B src/knowledge/cli.py audit --scope full`。不要将恢复目录或任何派生产物提交到 Git。

安全发布脚本位于 `tools/knowledge_release/`，仅生成本地投影，不改 Store、不推送。当前生产指针仅含版本、父版本、环境、提交时间及摘要；完整事务账本只在授权归档。

## 恢复历史 M002

使用历史 Tag 的独立工作树，由其中原来的恢复脚本和原版锁文件校验 [M002 历史 ZIP](https://drive.google.com/file/d/1FnOKAhuFmTmjEIgQhbGXsUgPBafebXYZ/view)：

```sh
git worktree add --detach ../sci-radar-m002-tag MAN-RUN-M002-SPROUT-2-V1
cd ../sci-radar-m002-tag
python tools/restore_production.py /path/to/M002-production.zip --output ../sci-radar-m002-restored
```

GitHub PR 审批不代替 SCI Radar K3 的审批与事务。候选树必须独立验收并获所有者明确批准后才可更新 main。
