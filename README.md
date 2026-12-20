# SCI Radar

工程源码包含 K3 证据保护、K4 研究归属和监管状态规则、只读质量扫描及隔离恢复工具。知识库写入须单独完成 K3 审批。工程合并不授予生产事务权限。

## 当前版本

仓库已有生产锁仍指向 `MAN-RUN-STRATEGY-COMBINATION-PILOT-V1`，共 1,700 条记录。最新本地正式版本为 `MAN-RUN-FIX03-BSI-PLAN-V2`，共 1,701 条记录。此次代码发布未替换生产归档、锁或历史 Wiki。完整的 1,701 条归档和正式 Wiki 仍需独立授权分发。仓库中的 knowledge/ 是历史阅读投影。

## 工程恢复

使用 Python 3.11+ 安装 requirements.txt。以下命令仅在有权使用仓库已有归档的环境运行。归档包含需单独核验许可的历史资料，请勿外传。

```sh
python -m pip install -r requirements.txt
python -B tools/bootstrap.py --output ../sci-radar-restored --development-overlay
python -B tools/apply_development_overlay.py --baseline ../sci-radar-restored/baseline
cd ../sci-radar-restored/baseline
python -B src/knowledge/cli.py audit --scope full
```

输出目录必须是仓库外的新目录。恢复不会执行生产事务。运行测试时在隔离恢复目录中执行以下命令。

```sh
python -B -W always::ResourceWarning -m unittest discover -s tests -v
```

部分 FIX03 测试需要经过授权的独立证据夹具。缺失时不得将未执行或失败的测试记为通过。开发覆盖清单及恢复限制见 [开发整改说明](docs/development-remediation.md)。

## 只读查询与质量检查

恢复后可读取 baseline/store、baseline/wiki 和 baseline/indexes。以下命令在恢复目录运行，输出须为新文件。

```sh
PYTHONPATH=src python -B -m knowledge.quality_cli --store store --output /tmp/sci-radar-quality.json
```

质量扫描只报告疑点，不修改事实。独立标准视图可用 `python tools/standard_view.py --view VIEW --manifest-sha256 HASH` 校验。视图须先经许可审核，清单哈希须由所有者通过独立渠道提供。加上 `--wiki` 或 `--query ID` 可读取视图。此模式不执行完整生产审计。

## 证据与分发

日常源码开发不依赖 Google Drive。K3 原件真实性校验需要可信 Evidence Bundle、原始快照和独立固定的 `SCI_RADAR_EVIDENCE_BUNDLE_SHA256`。完整恢复和生产审批须使用匹配的授权归档及锁文件。缺少原件时不得宣称完整验证。禁止上传受限、敏感或许可未知的原件。

## 可分发的独立索引

`public-index/` 是从 PubMed 论文索引摘要提取编号后形成的单项书目索引。分类为本项目派生标签。未复制论文正文或摘要，未核验全文、疗效、机构归属和生产 Fact。它不替代正式 Wiki 或 1,701 条生产 Store。

```sh
python -B tools/standard_view.py --view public-index --manifest-sha256 319efc8f38041f9f7d8cce834f9b2428cd8e87ad066565638c4f74aad14cf175 --wiki
python -B tools/standard_view.py --view public-index --manifest-sha256 319efc8f38041f9f7d8cce834f9b2428cd8e87ad066565638c4f74aad14cf175 --sources
```

清单哈希固定此索引版本。真实证据校验仍须独立获取可信原件。索引只提供离线只读查询，无法代替完整审计或 K3 审批。

标准视图测试在仓库根目录单独运行

    python -B -W always::ResourceWarning -m unittest discover -s tests -p test_standard_view.py -v

## V4.1 只读知识投影

`views/distributable-v4/knowledge.zip` 是独立的只读投影。生产锁仍指向原归档。V4 含 1,362 条投影记录，来源基线为 1,701 条生产记录。两者不能互相替代。

使用说明、固定哈希及证据边界见 [V4 投影说明](views/distributable-v4/README.md)。日常查询无需连接 Google Drive。K3 审批和完整生产审计仍需独立授权证据包及完整生产归档。

## GitHub 直接浏览

最新只读投影也以 [可浏览目录](views/distributable-v4/browse/knowledge/README.md) 保存。它与 V4.1 ZIP 逐文件一致，包含当前 Wiki、时间线、索引、事实与审核状态。此目录不包含完整历史快照正文、病例或受限原件。完整生产库和正式事务仍需授权归档及独立证据包。
