# SCI Radar 协作规则
- Git 仓库只分发已审阅源码及发布指针；生产 Store、历史运行、审批回执、患者相关材料及其衍生物只能在有访问权限的 Drive 归档内或 Git 外的恢复环境使用。禁止 git add -f。
- main 只接收已提交、已独立验收的生产版本。Manifest ID 同名 Tag 与 main 首发提交须一致。feature/*、ingest/*、maintenance/* 通过独立 PR 审查。
- PR 审批不是 K3 审批。知识变更须在授权环境核对生产基线，对精确的 ChangeSet 哈希执行 K3 validate → approve → commit，再做审计和 K4；不要直接编辑 Store 或用 Git 合并代替事务。
- 不凭工程验收升级医学证据。检查敏感信息时不要把命中值写进日志或 PR。
