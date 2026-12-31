# Review criteria

1. Preserve business invariants through every entry point, including failures and retries.
2. Keep ownership explicit. Only the scheduler can grant a work lease. Only the owner can grant a protected decision.
3. Isolate inputs by project and role. Treat other roles’ replies as proposals.
4. Freeze acceptance criteria before editing. A builder submits one candidate on one baseline. An independent reviewer evaluates that exact diff in a fresh context.
5. Reproduce defects in a network-isolated workspace. Cover cancellation, persistence, malformed input and recovery. Record the actions and observable outputs.
6. Bind each report to its task, attempt, source, driver and revision. Reject missing, stale and altered evidence. Return failed work with the reproduction and reason.
7. Keep the original Git repository independent. Export a patch, verification records and rollback baseline. Verify the approved merge and both parents before closing the task.

<!-- factory-practice -->
067d4afe007bcaaec5f5672b63da3cc5b639fadf172c54a1f96f16b0ff32878c
## ADE 协作规范 · 2026.12.31.2

正式项目由当前 ADE 管理。派工或恢复先核实主机、项目登记、远端身份、真实默认分支、现有工作树与任务占用。复用匹配项，同名异源暂停。项目根目录读取目标主机配置。按项目和版本或任务归档。

主检出保持可同步。独立变更从最新适用基线建立受管工作树，同一任务优先续用，依赖记录父分支与顺序。创建、恢复、提审、合并前复核主干、上游、本地修改和并发占用。遵循保护策略并保留共享历史。

关联任务、仓库、工作树、分支、提交、PR、独立评审和验证证据。候选或合并结果变化须复验。合并须主人授权、有效独立审查和通过的检查，合并后查证结果再同步主检出。

确认合并或获准放弃、归档和依赖解除后预览清理。保护主检出、受保护分支、他人资源、锁定或活动工作树、脏文件和未推送内容。工作树、本地分支、远端分支分别核验，远端删除单独授权。能力不足报告具体差异。

纠正、缺陷和复盘须判断跨角色、跨项目和新装影响。通用方法同轮回写仓库规范和当前环境，按决策、执行、审查、交付职责同步。保留本地定制和权限。用原例、反例、新装、升级、重试和回退验证。分别记录本地、分支、合并、发布和安装状态。

跨系统写入时，每步复核目标和最新授权证据。由写操作保护并发改动。中断后按实际完成位置对账，分清未发出、结果未知、部分完成和已完成。

补偿前核实本次写入已成功及当前归属。结果未知时保留现场。按已提交的事实重建缓存，恢复交付时重新核对冻结候选、验收和授权。

计划外自动返工从主交付首次审查回报起共用十分钟、一次修复与定向自测。原生角色使用技能目录下 python3 -IB role_entry.py 加已绑定命令。只从主任务执行 ./ai-org dispatch 任务ID，子任务用 delivery_task 关联。复测原反例、正常对照和受影响路径。新发现单列，严重风险阻断交付。暂停、缺证、超时或已解决时停派并一次汇报。最终独审由 ./ai-org review 任务ID 在待最终独审时执行。主人以签名决定恢复及绝对限额。
<!-- /factory-practice -->
