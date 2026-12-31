<p align="center">
  <a href="https://orca.dev/plugins/leonkou/orca-software-factory"><img src="images/software-factory.png" width="100%" alt="软件工厂 · 从任务到通过独立审查的补丁"></a>
</p>

<p align="center">
  <a href="https://orca.dev/plugins/leonkou/orca-software-factory"><img alt="在 Orca 中安装" src="https://img.shields.io/badge/Orca-Install-5b53e8?style=flat-square"></a>
  <a href="https://github.com/LeonKou/orca-software-factory/releases/latest"><img alt="最新版本" src="https://img.shields.io/github/v/release/LeonKou/orca-software-factory?style=flat-square&amp;label=release&amp;color=00b8a9"></a>
  <a href="LICENSE"><img alt="MIT 许可证" src="https://img.shields.io/github/license/LeonKou/orca-software-factory?style=flat-square&amp;color=2589df"></a>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp; | &nbsp; <a href="https://orca.dev/plugins/leonkou/orca-software-factory"><strong>在 Orca 中安装</strong></a> · <a href="#快速开始">快速开始</a>
</p>

**软件工厂（Software Factory）** 让你在 Orca 中把任务交给 AI。一个智能体写代码，另一个独立审查，工厂对同一份提交运行验收用例。**是否合并，由你决定。**

![任务 TALLY-106 从开发进入审查，退回返工，再次通过审查和验证后停在审批与交接栏。](images/task-replay.gif)

*隔离集成测试中的真实任务事件加速回放。*

## TALLY-106 为什么被退回？

任务只允许改 `cli.py`。我们故意在工作树中多留了一个未跟踪文件，工厂在送交独立审查前就发现了它。移除文件并重新派工后，新提交通过独立审查和全部[九项交付检查](#交付机制)，卡片停在了**审批与交接**栏。

<details>
<summary><strong>查看四个命令行用例的实测结果和交付件</strong></summary>

这个任务要求把两个无符号整数相加，并允许用户把结果保存到文件。验收程序在 Linux 沙箱里运行了候选代码。

| 用例 | 命令行参数 | 实测结果 |
| --- | --- | --- |
| 正常输入 | `2 3` | 输出 `5` 并换行 |
| 非法输入 | `-1 3` | 退出码为 2，错误写入标准错误流，标准输出为空 |
| 文件写入 | `--save 12 18` | 输出 `30` 并换行，`sum.txt` 与标准输出逐字节一致 |
| 回归检查 | `0 0002` | 输出 `2` 并换行 |

第二次尝试为提交 `0bca5d8` 生成了 `change.patch` 和 `notes.json`。交接记录列出了基线提交、补丁摘要、审查报告、验收证据和回退方法。任务最终状态为 `READY_FOR_HANDOFF`。

[查看命令行验收代码](runtime/payload/organization/runtime/gates/driver.py) · [查看九项交付检查](runtime/payload/organization/runtime/orchestrator/pipeline.py)

</details>

## 快速开始

执行任务需要 **Orca Desktop 1.4.248 或更高版本**和 **Linux x86-64** 执行环境。Windows 和 macOS 可使用快照查看器。插件界面支持简体中文、English、日本語和 한국어。

### 1. 安装插件，连接智能体

在 **设置 → 插件** 搜索 **软件工厂**，选择 `leonkou.software-factory`，核对权限并启用。打开 **安装与接入**，首次启用会离线建立一个空工厂。[在 Orca 查看插件](https://orca.dev/plugins/leonkou/orca-software-factory)

确认执行环境具备 `/usr/bin/python3`（3.9+）、SQLite JSON1、时区数据、Git，并确认 bubblewrap 能创建隔离命名空间。工厂需要可写的本地文件系统和 Orca 插件服务，升级和恢复会用到 `renameat2`。下面的命令行任务可以跳过浏览器工具下载。交接目录须支持硬链接。

派工会在调用模型前检查任务目录。若目录或硬链接检查失败，按提示的路径和错误码修复权限或文件系统后重试派工。若验收通过后写入交接件失败，任务进入 `HANDOFF_BLOCKED`。恢复硬链接能力后选择 **准备交接**，沿用本次开发和已验收候选。验收证据有变化时先选 **重新验证**。若 SQLite 繁忙，等待写入结束后重新查看任务。已完成的交接可直接核对记录。若租约中断，过期后先选 **恢复过期租约**，再选 **准备交接**。

新站点在 **智能体与技能** 中选择一种接入方式。模型请求可能会把项目上下文发送给选定的服务商，并产生费用。

- **Orca Bot** — 点击 **读取本地 Bot**，核对 12 个角色各自对应的唯一身份，选择 **核验并绑定**。如有缺失，只把缺失角色的创建提议粘贴到 Orca Bot 聊天中，逐张确认创建卡片。原生派工需要 Orca CLI 1.4.326 和已授权的运行编号。Codex 执行器另需 Codex CLI 0.173.0。
- **OpenCode** — 使用已有的 OpenCode 1.x CLI 和可用模型。若本地 OpenAI 兼容服务运行在 `http://127.0.0.1:11434/v1`，填写 `local/MODEL_ID`，把 `MODEL_ID` 换成实际模型标识。派工前先验证模型可用性。

### 2. 准备一个小型 Git 项目

在 Linux 终端执行以下命令，创建一个临时仓库。最后一行会打印仓库的绝对路径。

```sh
repo=$(mktemp -d) || exit 1
git init -b main "$repo"
printf '%s\n' 'print("pending")' > "$repo/cli.py"
git -C "$repo" add cli.py
git -C "$repo" -c user.name=Example -c user.email=example@example.org commit -m "Start counter"
realpath "$repo"
```

打开 **导入项目**，项目编号填 `counter`，粘贴刚才的绝对路径，点击 **导入或刷新**。工厂会复制当前分支已提交的内容，在托管副本里工作。原仓库由你管理。

### 3. 写清楚怎样才算通过

打开 **＋ 新建任务**，粘贴下面的 JSON。合同限定只能修改 `cli.py`，最多尝试三次，并且必须通过回放中的四类用例。

<details>
<summary><strong>展开并复制 TALLY-001 完整任务合同</strong></summary>

```json
{
  "id": "TALLY-001",
  "project_id": "counter",
  "title": "Save a sum from the command line",
  "goal": "Sum two unsigned ASCII decimal integers from 0 to 9999, allowing leading zeros. Print the sum and a newline. With --save, also write the same output to sum.txt. On invalid input, write an error to stderr only and exit 2.",
  "type": "feature",
  "risk": "low",
  "priority": "P1",
  "allowed_paths": ["cli.py"],
  "verification_profile": "python-cli",
  "acceptance_criteria": ["Reject signed numbers", "Preserve the trailing newline in sum.txt"],
  "budget": {"max_attempts": 3, "max_minutes": 25, "max_changed_lines": 150},
  "required_evidence": ["positive", "negative", "persist", "regression"],
  "cases": [
    {"check": "positive", "args": ["2", "3"], "exit": 0, "stdout": "5\n"},
    {"check": "negative", "args": ["-1", "3"], "exit": 2, "stdout": ""},
    {"check": "persist", "args": ["--save", "12", "18"], "exit": 0, "stdout": "30\n", "file": "sum.txt", "content": "30\n"},
    {"check": "regression", "args": ["0", "0002"], "exit": 0, "stdout": "2\n"}
  ]
}
```

</details>

点击 **冻结并入队**，打开 `TALLY-001`，选择 **派工与独立审查**。使用原生派工时，先填写已授权的 Orca 运行编号。开发和审查分别回复后，各点击一次 **收取回执**。

### 研发入口、阶段和用量

所有研发（包括一行修复）都由 AI 研发总负责人接单。主人在面板入队时，原入口为 `owner`、关联号为任务 ID。个人秘书使用 `./ai-org intake`，从标准输入传 JSON。插件同一入口为 `factory.action` 的 `action=intake`，输入放入 `contract`。用 `kind=development` 或 `mixed`、`origin=assistant`、唯一 `reference` 和仅含研发部分的 `development` 合同接单。混合事务的其他部分由个人秘书办理。用同一来源、关联号和 `kind=result` 取回总负责人汇总的状态、原工件引用、成本和阻断。按 `reply.message_id` 去重。消息存入站点 SQLite，宿主负责把结果呈现到原会话。直接查询进度只需 `{"kind":"progress","task":"FIX"}`。接单和查询均不唤醒模型。

`./ai-org stage FIX` 显示冻结计划、主交付、下一步、证据、调用明细和待办。原生角色可从技能目录运行 `python3 -IB role_entry.py stage FIX`。总负责人用 `dispatch FIX` 启动任务。原反例返工及定向自测共一次，待最终独审时用 `review FIX`。重复派发已交接版本时复核并复用工件。手动复核按阶段去重。相同项目的规范化验收条件共用主交付，显式子单填写 `delivery_task`。已登记合并或主人批准撤回后，可在新基线上另行冻结。升级前任务保留原保护。新任务在核验实际预约与结算后沿用合同期限，缺少替代控制时回退 600 秒。可通过 `budget.rework_seconds` 收紧。

合同可用 `stage_calls` 下调 build、review、repair、final、legacy（各 1）和 recheck（3）上限。0 停派。组织和项目日额度达 70% 预警、85% 限收尾、100% 停派。同因连续两次无进展即停。耗时测试等待不计次数。原有签名恢复入口为 `rework-scope` 和 `rework-authorize`。指挥台报告按项目、主交付和阶段显示派工与回执覆盖。输入、输出、缓存为提供方原始口径，仅有可核账单时展示费用。未知费用时使用派工次数、并发、时间限额。插件调用覆盖任务内 Codex、ADE 和 Orca 原生消息。插件外原生 worker-start、独立聊天及第三方直接调用需宿主接入。模型内部步骤与工厂派工按不同口径计数。

### 4. 核对补丁和验收结果

在任务详情里查看审查意见和验收结果。遇到返工，先核对退回原因，再重新派工。点击 **检查门禁**，待任务进入交接状态，保存 **change.patch** 和 **notes.json**。将下面的路径换成实际保存位置，即可在原仓库检查补丁能否应用。

```sh
git -C "$repo" apply --check /path/to/TALLY-001-change.patch
```

## 交付机制

| 你关心的问题 | 工厂如何核验 |
| --- | --- |
| **改动有没有越界？** | 冻结任务时记录基线、允许修改的文件、预算和必需证据。工作树里多出的文件也能触发返工。 |
| **谁审查了代码？** | 审查员使用独立会话。缺少审查结论或存在 P0、P1 问题时，工厂会阻止交接。 |
| **测试跑的是这版代码吗？** | 证据必须对应同一项目、任务、尝试次数、源码、验收程序和提交。代码一变，旧结果随即失效。 |
| **谁来合并？** | 工厂提供补丁和可复核的交接记录。由你执行合并，插件不会向原仓库推送。 |

插件内置 [12 个角色技能](runtime/payload/organization/skills) 和 [15 条工作流](runtime/payload/organization/config/routing.yaml)，覆盖调研、开发、审计、恢复等工作。P3 自动验收支持 **单文件 Python 命令行程序**和**独立离线 HTML 页面**。验收页面时，先写清用户操作和预期结果，再检查 Playwright 截图、轨迹和录像，用 Bombadil 探索异常操作。

<details>
<summary><strong>看板、角色绑定与本人审批</strong></summary>

**交付看板**读取已提交的任务事件，重连后按数据库和事件序号继续。**快照控制台**读取最近生成的报告。[首次启动的看板](images/board.png) · [工厂初始快照](images/snapshot.png)

工厂核对已启用 Bot 的登记身份、唯一角色名和技能摘要。绑定按站点固定，同版技能直接复用。缺少技能或识别到受支持的旧版角色技能时，工厂会随请求携带已核验副本。其他文件冲突会阻止绑定。将技能写入 Bot 主目录需要单独在桌面对话框中确认。

可以用已授权的运行编号发起只读随机挑战。回执校验运行编号、聊天归属、会话、时间和挑战内容。同一运行、角色及身份重复验证会复用回执，再次实测需要新的运行编号。**向选定 Bot 提问**会另发一条包含项目上下文的请求。OpenCode 为各角色分配独立智能体，隔离数据目录、禁用工具调用、限制时长并关联回执。

在 **待决策** 中确认打开工厂终端，亲自输入操作和编号。登记已完成的合并需要限时授权。托管仓库的 HEAD 必须指向该合并提交，文件树须与验收结果一致。双亲合并的父提交须对应基线与候选。压缩合并的父提交须为基线，并关联已核验的 PR。

在主检出或任务树的审批终端都能补确认。工厂会复核本人身份、授权范围和证据。同步或登记前，请关闭两棵树中的终端并结束并发作业。每次写入前都会检查占用。登记前会在宿主返回后再次核对主检出、托管副本和任务树。分支、目录或认领变化时，请保全本地改动，恢复原批准范围后重试。若远端主干已前进，请重新同步并核对新的登记申请。批准和登记均核对远端仓库、当前默认分支、PR 目标及最新提交。原合并已退出主干历史或平台无法核实时，登记会暂停。

</details>

<details>
<summary><strong>项目工作树、交接恢复与参考技能</strong></summary>

合同 `required_checks` 列出必须成功的检查名。单账号将 `stage` 返回的 `review_comment` 作为独立一行，由 PR 作者在对应 PR 评论留档。系统另核验独审实例、原文、候选和工件。现场独审仅做只读预检，安装和部署留给授权交付环节。已登记的托管合并由 `./ai-org deploy-request TASK TARGET` 申请目标专属批准，外部部署程序在写入前调用 `./ai-org deploy-check TASK TARGET`，核对退出码、PASS、commit、target、expires，任一缺失均停止。该命令只执行预检。

本仓库的只读 PR 作业名为 `factory-delivery`。管理员可在 GitHub 默认分支规则集要求 PR、严格最新基线和该检查，选择 GitHub Actions 作为来源，并保留已有必需检查、评审和更严格规则。用 `gh api repos/OWNER/REPO/rules/branches/BRANCH` 及 `gh api repos/OWNER/REPO/branches/BRANCH/protection` 核实生效范围、来源与旁路权限。用故意失败的测试 PR 核验合并被拦截。工作流仅运行包和调度检查，授权由主人另行确认。

在 **导入项目 → 项目工作树** 核对本机登记、真实默认分支和任务，创建或关联受管树。通过本地交付门禁后快进至候选，自行推送并通过对比链接开 PR。核验独审、CI 与主人审批后由主人在 GitHub 完成合并。同步时核对双亲或压缩合并及文件树，再审批登记，解除依赖后归档。清理须先预览，仅移除工厂创建的空闲工作树，保留本地分支，远端删支另行申请。外部业务仓库和工作树由用户管理，卸载前按需导出审计与归档记录。

使用相同项目编号和路径点击 **导入或刷新**，可快进同分支的干净托管副本。先完成进行中的工作流，并完成或取消在途任务。取消或失败后可申请放弃认领，审批后重复操作，保留工作树与分支。占用、依赖或未推送改动都会阻止释放。Git 已前移但刷新中断时，重复 **导入或刷新**。工厂会核对持久意图、检出身份和托管分支的 reflog。若不匹配，请保全检出并检查引用日志。移除只指向已核实的 Orca 实例，确认移除后，同一工作树待批和延后的清理申请自动失效。

PR 合并前主干先行时，先同步主检出，再从任务详情选 **撤回未合并交接**。尚未关联工作树的本地任务只需任务编号。在决策中心核对新旧基线、候选和工件，批准后重复操作。刷新项目，以新编号重新冻结合同和验收。建树已明确终止时先核实分支与工作树空缺。结果未知时保留认领，重试核对原请求或迟到实例。

同步中断后，在 **导入项目 → 项目工作树 → 审计记录** 的 `ade.sync-partial` 中核对各分支实际位置。若 `indexPending` 为真，请在对应检出运行 `git status` 和 `git diff --cached`，保全原始文件，与改动人核对暂存内容，待检出干净后重试。系统会复核托管评审、检查和交接工件，证据变更后按提示补确认，再单独审批登记。

两棵树均已前移但补丁或清单缺失、损坏时，重试 **验明合并并同步**。恢复时，系统会记录原件摘要，在首次覆盖前把现存文件保存到交接目录下的 `recovery-*` 子目录。复验、复审和准备交接会接续未完成的备份。中断后新到的不同内容会另存于同级的 `superseded-*` 目录。若写入时又出现新文件，请核对该文件并重试交接。清单中的任务、目标、检查结论或回退说明与当前证据不符时，两种文件的导出和登记都会暂停。系统核实仓库、分支、合并结果和平台证据，从冻结候选重新验收并生成交接文件。在决策中心补确认后再次同步，再单独审批登记。重试会从已提交记录恢复任务与审批文件。新复审或验收证据提交后，旧的补确认与登记申请随即失效。登记完成后若托管检查变化，请重新同步，核实新的补确认。

出现 **合并后复核失败** 时，重跑失败的审查或验收，再同步补确认并单独审批登记。需要另建修复任务时，经批准执行 **解除认领并保留文件**，保留合并事实和审批链，在最新基线上冻结修复任务。

复审或复验通过后请重新导出交接记录，旧清单可用 **准备交接** 重建。合并前工件变化需要重新提审和批准。远端已合并时直接执行 **验明合并并同步**，按提示补确认后重试，再单独审批登记。登记后主检出随主干前进时，重新同步核对祖先关系，并重新预览清理范围。刷新项目或后续任务同步后，托管副本须符合该项目同源同分支的最近一次有效写入记录。请保持检出干净，已归档的任务也需重新同步并按提示补确认。

在 **智能体与技能 → 本地参考技能** 预览目录或 ZIP，按名称核对正文、权利、依赖与共享范围，再选择角色和触发词。只保存选定的 SKILL.md，仅当获准角色的原始合同目标或用户问题命中时，才将参考文本送入所选模型。同源同名的非空版本须与保留的历史摘要一致。可核验匹配、回退及移除，更新后可检查角色与工具覆盖。

</details>

<details>
<summary><strong>浏览器验收工具、下载与许可</strong></summary>

执行机需先安装 Node.js。打开 **安装与接入 → 安装已校验的浏览器工具**，核对清单后确认从官方来源下载，或选择已按锁文件布局备好的本地绝对目录。下载约 211 MB，校验后的工具约占 388 MB，另需为工作区、录像和备份预留空间。

工厂启用工具前会核验六个固定来源的下载内容和 127 个选定文件。安装过程只写插件数据区，跳过包安装脚本。仓库保存校验元数据，二进制文件来自发布方或指定目录。下载器只接受固定地址及 GitHub 发布资产的 HTTPS 重定向。[工具锁文件](runtime/payload/dependencies.lock.json) · [来源与摘要](toolchain.py)

| 组件 | 上游条款与版本 |
| --- | --- |
| Playwright Core | 1.66.0, Apache-2.0 及软件包声明。 [Microsoft](https://github.com/microsoft/playwright) |
| Chrome Headless Shell | Chrome for Testing 160.0.8195.19, Linux x64. 请核对 Chrome 条款及所含组件的许可。 [条款](https://www.google.com/chrome/terms/) |
| Playwright 录像工具 | FFmpeg 修订版 1013，附 LGPL v2.1 声明。 [浏览器下载](https://playwright.dev/docs/browsers) |
| 验收解码器 | imageio-ffmpeg 0.6.0 提供的 FFmpeg 7.0.2。封装库采用 BSD 条款，指定的静态 FFmpeg 构建声明为 GPL v3 或更高版本。 [PyPI](https://pypi.org/project/imageio-ffmpeg/0.6.0/) · [FFmpeg](https://ffmpeg.org/legal.html) |
| 中日韩字体 | Noto Sans CJK SC Regular，来自 notofonts，SIL OFL 1.1。 [许可](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |
| 异常探索 | Bombadil 0.9.0, MIT. [发布页](https://github.com/antithesishq/bombadil/releases/tag/v0.9.0) |

</details>

<details>
<summary><strong>更新、接入已有工厂与恢复</strong></summary>

- **目录安装。** 开启 **自动更新插件**。Orca 在启动时和每六小时检查更新。社区和自定义目录的新版本从首次发现起等待 12 小时。首次从 1.x 升级需确认新增权限，后续同源同权限版本可自动更新。通过 Git 或文件夹直接安装的插件需手动点击 **更新**。[Orca 更新策略](https://github.com/stablyai/orca/blob/main/docs/reference/plugin-authoring.md)
- **自定义目录。** 在 **⋯ → 目录源** 添加 `https://github.com/LeonKou/orca-software-factory.git`，指定 `main` 并从该目录安装。每个安装实例跟随选定的目录。切换来源前先导出所需数据。
- **维护与恢复。** 手动升级和恢复前先停派。这里可以检查健康状态、恢复过期租约、创建命名备份。兼容升级会先备份站点，再持有独占锁原子替换已核验的运行时。仍有活动任务、数据不兼容或检查失败时，解决阻塞后在 **安装与接入** 重试。工厂保留停派状态和手动回滚选择。回滚到旧引擎后，需使用兼容插件或重新执行已验证的升级。
- **已有工厂。** 在 **安装与接入 → 只读接管** 选择带任务库的兼容工厂根目录。v1 HTML 看板可通过 **本地软件工厂根目录** 接入，使用 `./ai-org dashboard` 刷新快照。
- **迁移。** 用相同项目编号和基线文件树登记干净副本，停派后检查 P3 逻辑导出文件，核对 SHA-256 再导入。迁入的合同需要重新审批，后续写入前可以撤回。

</details>

<details>
<summary><strong>权限、数据与卸载</strong></summary>

插件进程以当前用户身份运行。设置和存储权限用于保存站点与语言，工作区权限用于识别审批目标，终端权限用于打开审批命令。插件不发送分析统计请求。[查看权限清单](orca-plugin.json)

**禁用**会停止插件并保留数据。**卸载**会删除插件代码和 `plugins-data/<plugin-key>/factory` 下的托管副本、任务库、回执、临时文件与内部备份。请提前将交付件和所需备份另存到该目录之外。Orca 没有独立的插件卸载回调。外部仓库、已接入实例、自建 Bot、另存的技能、导出文件、模型账号和安装包由你单独管理。

</details>

## 参与贡献

有补丁绕过了本该拦住它的检查？欢迎[提交问题](https://github.com/LeonKou/orca-software-factory/issues/new)，附上脱敏后的最小任务合同、运行环境、预期和实际结果。一个可复现的失败案例，就能成为下一条回归测试。

[提交拉取请求](https://github.com/LeonKou/orca-software-factory/pulls)前，请在仓库根目录运行以下检查。

```sh
orca plugin validate . --json
orca plugin check . --json
orca plugin test . --json
```

<details>
<summary>维护者发布流程</summary>

在 `main` 提交版本信息后，发布匹配的 `vX.Y.Z` 标签和 GitHub Release。目录工作流会固定标签对应的提交和精确的 Orca 内容摘要，保留旧版本，并拒绝不匹配或重复使用的标签。社区目录独立索引带有 `orca-plugin` 主题的仓库新标签。

</details>

[MIT 许可证](LICENSE) · [历史版本](https://github.com/LeonKou/orca-software-factory/releases) · [在 Orca 中安装](https://orca.dev/plugins/leonkou/orca-software-factory)
