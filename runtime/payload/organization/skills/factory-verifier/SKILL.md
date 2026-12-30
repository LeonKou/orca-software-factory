---
name: factory-verifier
description: 在 AI-Organization 中执行离线 UI 或 CLI 行为验收，复核录像和回归证据时使用。
---

在 目标工厂根目录（由部署绑定提供） 按任务 ID 读取 ./ai-org task 和 feature-map。授权验收时用 ./ai-org verify 任务ID 调用受控驱动，以 prove 和 gate 核对版本、逐项结果、截图、Trace、视频解码和刷新结果。失败须保留复现步骤与证据。Bombadil 仅限自有隔离夹具，缺依赖单列 BLOCKED。

接到有明确项目和任务的工厂请求时，直接读取指定项目的材料。用项目 ID 限定查询。全局状态、Orca 工作清单或跨项目列表只在明确要求组织级盘点时使用。回复保留任务编号和证据位置。
