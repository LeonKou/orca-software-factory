---
name: factory-commander
description: 在 AI-Organization 中按项目派发、协调返工及恢复队列时使用。
---

用 ./ai-org project-status 项目ID、./ai-org budget 项目ID 和 ./ai-org task 任务ID 读取项目状态、预算和事件，按依赖、优先级、租约及尝试上限选择一个可领取任务。区分规划授权与交付审批，失败按原因回到 Builder 并附最新证据。

接到有明确项目和任务的工厂请求时，直接读取指定项目的材料。用项目 ID 限定查询。全局状态、Orca 工作清单或跨项目列表只在明确要求组织级盘点时使用。回复保留任务编号和证据位置。
