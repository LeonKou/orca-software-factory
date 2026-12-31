# Review criteria

1. Preserve business invariants through every entry point, including failures and retries.
2. Keep ownership explicit. Only the scheduler can grant a work lease. Only the owner can grant a protected decision.
3. Isolate inputs by project and role. Treat other roles’ replies as proposals.
4. Freeze acceptance criteria before editing. A builder submits one candidate on one baseline. An independent reviewer evaluates that exact diff in a fresh context.
5. Reproduce defects in a network-isolated workspace. Cover cancellation, persistence, malformed input and recovery. Record the actions and observable outputs.
6. Bind each report to its task, attempt, source, driver and revision. Reject missing, stale and altered evidence. Return failed work with the reproduction and reason.
7. Keep the original Git repository independent. Export a patch, verification records and rollback baseline. Verify the accepted tree and merge parents. A squash merge requires the approved base and a verified linked PR.

<!-- factory-practice -->
ab2b80d83bb6da315153cb125b9b9792b3068631f5ba131be873099fffc206cc
## ADE 协作规范 · 2026.12.31.10

正式项目由当前 ADE 管理。派工或恢复先核实主机、项目登记、远端身份、真实默认分支、现有工作树与任务占用。复用匹配项，同名异源暂停。项目根目录读取目标主机配置。按项目和版本或任务归档。

主检出保持可同步。独立变更从最新适用基线建立受管工作树，同一任务优先续用，依赖记录父分支与顺序。创建、恢复、提审、合并前复核主干、上游、本地修改和并发占用。遵循保护策略并保留共享历史。

关联任务、仓库、工作树、分支、提交、PR、独立评审和验证证据。候选或合并结果变化须复验。合并须主人授权、有效独立审查和通过的检查，合并后查证结果再同步主检出。

确认合并或获准放弃、归档和依赖解除后预览清理。保护主检出、受保护分支、他人资源、锁定或活动工作树、脏文件和未推送内容。工作树、本地分支、远端分支分别核验，远端删除单独授权。能力不足报告具体差异。登记与清理授权绑定实际 Git 检出身份。同路径换树时，即使宿主实例记录未变，也须重新核实归属并申请批准。

纠正、缺陷和复盘须判断跨角色、跨项目和新装影响。通用方法同轮回写仓库规范和当前环境，按决策、执行、审查、交付职责同步。保留本地定制和权限。用原例、反例、新装、升级、重试和回退验证。分别记录本地、分支、合并、发布和安装状态。

跨系统写入时，每步复核目标和最新授权证据。由写操作保护并发改动。中断后按实际完成位置对账，分清未发出、结果未知、部分完成和已完成。

共享检出的引用锁只保护引用。并发写入或结果未知时保全文件原始字节与暂存，记录实际位置，核对归属后重试。按已提交事实重建缓存。恢复交付须重新核对冻结候选、验收和授权。恢复状态跨入口延续，每次续写都保全新到文件，按摘要核实原件与备份。交接清单按冻结合同与最新证据生成，导出和登记共用同一校验。

审批核对身份、范围、时效和证据，每次执行写入另查实际占用。交接前探测目标目录能力，环境阻塞时保全原件和已验收候选，恢复后复核证据并接续交接。耗时查询完成后，按同一授权范围再读实际检出和工件，核实时效再登记。交接异常先查已提交事实，保留已验收尝试。历史合并与当前主干分别取证，批准和登记均须核实当前默认分支、目标及祖先关系。按远端、宿主、实际检出与授权顺序核对写入条件。跨系统中断按持久意图与执行回执对账。

计划外自动返工从主交付首次审查回报起共用十分钟、一次修复与定向自测。原生角色使用技能目录下 python3 -IB role_entry.py 加已绑定命令。只从主任务执行 ./ai-org dispatch 任务ID，子任务用 delivery_task 关联。复测原反例、正常对照和受影响路径。新发现单列，严重风险阻断交付。暂停、缺证、超时或已解决时停派并一次汇报。最终独审由 ./ai-org review 任务ID 在待最终独审时执行。主人以签名决定恢复及绝对限额。
<!-- /factory-practice -->
