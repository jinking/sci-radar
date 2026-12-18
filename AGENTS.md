# SCI Radar 协作规则
- 先读 README.md。以本次检出的 production-lock.json、PRODUCTION_MANIFEST.yaml 和通过校验的生产归档为准。先执行 python -B tools/bootstrap.py，再进入输出的 baseline/ 工作。不得从旧 knowledge/ 推断生产是否收录某项研究。
- 仓库为受限私有环境。仅允许已授权的完整生产归档及锁文件进入生产分发路径。禁止公开仓库、外传病例和受限原件、提交凭证、将恢复目录或临时材料直接加入 Git。外部 Agent 须具有完整资料的读取授权。
- 本批新增 14 条 Fact 和 1 条申办关系保持 pending。不得把工程验收视为医学证据升级。154 条署名线索不自动建档。
- 任何校验失败均停止写入。知识变更须核对生产基线和证据，执行精确 ChangeSet 的 K3 validate → approve → commit、K4、全量审计和副本回滚验证。Git 审批不能替代 K3。不得直接编辑 Store。
- main 仅接收独立验收及所有者明确批准的候选内容。保留历史 Tag。未经批准不推送新版本、不调整定时任务。
