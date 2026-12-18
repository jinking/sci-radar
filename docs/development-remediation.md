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
