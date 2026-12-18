# 隔离整改开发分支

本分支包含 R01 回归测试、K3 受限纠正操作和 K4 SCI 统计筛选的候选代码。
生产归档、锁文件和 Store 保持原样。候选 ChangeSet 和原始证据不随代码发布。

## 隔离验证

需要 Python 3.11+ 和 PyYAML。输出目录必须位于仓库外且尚不存在。

```sh
python -m pip install -r requirements.txt
python -B tools/bootstrap.py --output ../sci-radar-dev
python -B tools/apply_development_overlay.py --baseline ../sci-radar-dev/baseline
cd ../sci-radar-dev/baseline
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -v
```

bootstrap 校验 overlay 的原始和开发文件哈希，再恢复原生产归档。也可传入 --development-overlay 强制要求存在 overlay 清单。
apply_development_overlay.py 仅在独立恢复目录应用源码和测试，检查 Store Digest 保持不变。
bootstrap 不应用开发代码。未登记的源码差异或哈希不匹配会阻止恢复。
主干发布须重新完成独立审核和所有者批准。Git 合并不能代替 K3 审批或提交。

## 已知限制

R02 历史版本和 R04 实际基线仍有证据缺口。R05 直接克隆和完整权限尚待独立核查。
代码中的纠正操作限定于已审核的具体记录和来源。所有候选须由授权人员独立复核。

## CR-01 至 CR-04 开发整改

本轮开发代码继续通过 `development-overlay.json` 应用。生产归档、锁文件和 Store 不变。更新开发文件时，只更新对应的 development_sha256，保留原始文件哈希。

### 原始证据

精确纠正操作在 validate、approve 和 commit 边界重新读取本地快照。缺失、路径越界、符号链接、哈希不符、来源身份不符和 raw_ref 不符均阻断操作。远程链接、受限来源和缺失来源不能代替本地原件。

新证据需要由授权人员独立核验。将快照放在隔离基线的 `snapshots/` 下。将独立核验的清单放在 `evidence-bundle/manifest.json`。通过受信任的部署配置设置 `SCI_RADAR_EVIDENCE_BUNDLE_SHA256` 为清单的 SHA-256。禁止从 ChangeSet 或未核验的附件自动生成信任值。缺省不加载外部清单。原件和清单不得自动提交 Git。

清单采用 JSON，schema_version 为 1。entries 以 evidence_id 为键，值包含 evidence_id、raw_id、raw_version_id、source_url、source_sha256、source_snapshot_path、raw_availability、access_status。多来源事务还须在 transactions 中以 raw_id 为键记录 raw_version_id、content_sha256 和 evidence_ids。清单及原件应由授权人员从独立来源核验。已有 Store 证据只有在其内容有明确本地哈希且 Store 完整性通过时才可作为锚点。历史缺失字段保持原样。

### 研究身份与监管状态

K4 使用统一的 study_eligibility 判定。只有 identity_status 为 confirmed、疾病范围为 SCI 且证据状态符合规则的研究参与阶段统计。历史记录未设 evidence_status 时按 legacy_record 处理，仅代表可使用现有结构化研究身份，不能证明疗效。待核验记录保留在索引和 Wiki，身份变化会改变快照签名。

监管事件可选携带 regulatory_decision。字段包括 authority、product_id、indication、region、decision、decision_kind、decided_at、verification_status、evidence_ids。对应 Evidence 需有 source_type=regulatory_file、verification_status=verified、source_url 和匹配上述决定字段的 regulatory_assertion。事件也须为 verified。批准、许可、申请、临床试验授权和销售分别记录。510k_clearance 仅接受 cleared，pma_approval 和 marketing_approval 仅接受 approved。indication 使用 spinal_cord_injury 表示 SCI。最新决定按机构、产品、适应症、地区、决定类型及可选 authorization_id 分组。历史事件保留。旧标题和新闻不产生许可结论。ARC-EX 旧事件缺少结构化核验字段，保留供人工复核。

### 补丁恢复

补丁先核对生产锁、归档、Manifest、Store 和全部文件哈希。目标必须是独立恢复目录。中途失败会恢复目标文件。进程中断留下日志目录时，在相同代码版本下运行以下命令恢复，再重新应用。

```sh
python -B tools/apply_development_overlay.py --baseline ../sci-radar-dev/baseline --recover
```

Windows 原生环境尚未验证。证据快照的安全读取使用 POSIX 的 O_NOFOLLOW 和 dir_fd。工程测试使用合成夹具。真实医学审核仍需取得原件和独立核验清单。
