# Software Factory HUD · 软件工厂

**[▶ 观看完整演示 · Watch the 17-second demo](https://leonkou.github.io/orca-software-factory/)**　[MP4](https://leonkou.github.io/orca-software-factory/HUD-demo.mp4) · [WebM](https://leonkou.github.io/orca-software-factory/HUD-demo.webm)

[![并发光标更新项目状态与指标，点击播放完整视频 · Watch the full Software Factory HUD demo](images/hud-preview.gif)](https://leonkou.github.io/orca-software-factory/)

录制使用合成样例。完整视频展示并发光标、指标变化、质量详情和停止后恢复快照。

Recorded with synthetic data. Watch concurrent cursors update the dashboard, open quality details and restore the original snapshot.

## Factory 2.0 · Review build / 审查版

This branch adds a managed P3 execution site, a live five-column board, an isolated rehearsal and the original Snapshot HUD. The public catalog still points to the v1.0.1 snapshot viewer. The linked video shows that viewer's synthetic demo. Both HTML panels open directly in a browser. Choose **Demo** to see synthetic data. English, 简体中文, 日本語 and 한국어 are available in the language picker. Task titles, source diagnostics, contracts and evidence retain their original language.

本分支提供托管工厂、五列实时看板、隔离验收和原快照控制台。当前商店稳定版 v1.0.1 提供快照查看功能，页首为该版合成数据演示。直接打开 **index.html** 或 **snapshot.html** 可离线查看界面，点击演示后才载入合成数据。原始合同、证据和引擎原文按源记录显示。

### Install from Orca / 在 Orca 中安装

1. Use a plugin-enabled Orca Desktop (manifest minimum 1.4.248). For the private offline edition, extract the supplied ZIP. In **Settings → Plugins**, install the **software-factory** folder and approve the trusted worker after reviewing the source and permissions. Keep the archive beside this folder. A local folder install and a Git install can have distinct publisher identities and separate data. Use the same source for upgrades.
2. Orca starts the resident worker on enable. It checks its installation identity, probes the machine, verifies the archive and embedded file hashes, initializes an owned database, stages 12 role skills, checks 127 tool files and generates the dashboard. **Setup** shows the result. A missing component or a failed check blocks setup. Supply the authorized archive path or a direct HTTPS URL there and retry. HTTPS requests require explicit confirmation and reject redirects, URL credentials and query strings.
3. The required Linux x86-64 component is `factory-portable-2.1.0-p3-linux-x86_64.tar.gz`, 169,816,968 bytes. SHA-256 `c1faf66a04291ac2244653e6ea94cfe7d725737b721ef2481ecc3d79617c1556`. It is separately supplied to authorized operators. The public source tree omits this component pending redistribution review. A public Git install alone therefore requires a component source.
4. P3 pins Python 3.9.19, SQLite 3.34.1 with JSON1, Git 2.47.3, Node 22.20.0, glibc 2.34 and bubblewrap 0.6.3 with working namespaces. Allow at least 8 GiB of free space. The host must also support atomic directory exchange, hard links, fontconfig and Asia/Shanghai zone data. Windows, macOS and unsupported architectures can use the snapshot viewer and offline demo. Execution requires an eligible Linux host. This review build has no remote-node relay or system package installer.

私有离线包解压后，在 Orca 插件页选择 **software-factory** 子目录，保留同级 P3 文件。审阅权限并启用后，常驻工作进程自动校验组件、创建站点和任务库、暂存 12 个技能、检查工具与生成快照。**安装与接入** 显示缺失项，可补充授权的本地归档绝对路径或 HTTPS 直链重试。公开源码包需要另行提供上述组件，P3 尚待外发审查。Windows 等平台可看快照和显式演示，执行需在符合锁定版本及沙箱要求的 Linux x64 宿主上进行。

### Run a workflow / 操作流程

- **Setup → Run isolated acceptance** runs two examples with synthetic role replies, real browser actions, recordings, fault exploration and an independent review program. Open **Rehearsal** to inspect the separate database. Reset discards the rehearsal site. The normal board reads committed task events, follows a database-specific cursor, and catches up after reconnecting. A refreshed baseline and idle polls produce no artificial work. Only events with a recorded actor receive an actor cursor.
- **Agents & skills** lists the twelve role proposals and staged skills. In an Orca bot chat, request an offer for each missing bot and accept each card personally. The plugin API has no bot-creation method. Use **Discover local bots** to see destination paths. Save each matching skill as `skills/factory-ROLE/SKILL.md` in its chosen bot home using the desktop file dialog. Review existing files before saving. Select 12 distinct enabled identities and choose **Verify & bind**. The P3 Orca adapter pins Orca CLI 1.4.326 and Codex 0.173.0. Binding verifies identities and skill hashes. It leaves native replies unverified until real round trips. A site's binding is fixed. **Ask selected bot** includes project context and requires an authorized run. Save the request ID and use **Receive reply** on the same site.
- **OpenCode** is an alternative binding on a fresh site. A pre-existing OpenCode 1.x CLI and an available model are required. For a local OpenAI-compatible endpoint at `http://127.0.0.1:11434/v1` enter `local/MODEL_ID`. Each request gets a dedicated role agent, isolated data directories, tool-deny permissions, a deadline and a correlated receipt. Verify model availability separately. Model requests can send project context to the chosen provider and incur costs.
- **Import project** clones a local Git repository's committed branch into plugin storage and runs registration and audit. Use **New task** to load a P3 contract JSON or create the isolated UI example. P3 supports scoped single-file CLI and offline HTML workflows. In a task, choose **Dispatch & review**. Native execution requires an authorized Orca run ID and a separate **Collect reply** for the builder and reviewer. Inspect review findings, verification JSON and recordings. Rework returns to the board. A handoff requires all nine gates. Save the patch and notes from its task before removing the plugin.
- **Decisions** opens a local Factory terminal after confirmation. Switch to it and manually confirm the operation and ID. Merging is an owner action. Recording an existing merge requires time-limited approval, the matching two parents, accepted tree and the commit at the managed repository's HEAD. The plugin never types owner approval or pushes changes to your original repository.
- **Setup → Attach read-only** connects an existing compatible factory root with a task database. **Snapshot HUD** also supports v1 HTML dashboards through the **Factory directory** setting. Generate or refresh an external snapshot with `./ai-org dashboard`. For a managed transfer, register the same project and base tree first, stop dispatch, inspect a P3 logical export, review its SHA-256 and import it. Contracts require fresh approval. Undo is available before further writes.

先用 **安装与接入 → 运行隔离验收** 验证双项目，切到 **隔离验收** 查看证据。正式运行从 **智能体与技能** 选择平台。Orca 的新增 Bot 需由 Bot 聊天发起提议并由主人逐张确认，按面板列出的路径保存对应技能，选定 12 个独立身份再核验绑定。登记与原生回执分别核验。OpenCode 可在新站点绑定本地模型。绑定后依次导入 Git 项目、冻结任务、派工、复审、核对录像与异常测试、申请审批、保存交付件。审批必须由主人切到新建的本地终端输入。既有实例支持只读接入，也可用停派后的 P3 逻辑导出在同基线项目上迁入合同并重走审批。

### Storage, recovery and permissions / 恢复与卸载

The worker runs under your account. It uses settings and storage for the site and locale, workspace access to identify a local approval target and terminal permission to open the approval command. The installed engine, cloned projects, database, lab, receipts, temporary files and local recovery copies live under Orca's `plugins-data/<plugin-key>/factory`. **Maintenance** stops dispatch, checks health, recovers leases and manages named backups, upgrades and rollback. Stop dispatch before a version change. A rolled-back older engine requires a compatible version or another verified upgrade. Keep the original installation source and export any needed handoff or backup outside that directory before uninstalling.

Orca's standard uninstall removes the installed code and its plugin data. Disable stops the worker while retaining data. Orca supplies no dedicated plugin uninstall callback. User-created bots, exported skills, external projects, existing installations, chosen output files, model accounts and installer downloads remain user-owned. Remove a bot or saved skill separately only if you created it for this site and have no further use for it.

**维护与恢复** 支持停派、健康检查、租约恢复、命名快照、升级与回滚。标准卸载会删除插件代码和托管数据，包括克隆、任务库、验收站点和内部备份。请提前保存所需交付件和备份。外部项目、已接入实例、用户单独创建的 Bot、另存的技能与安装包由用户管理。禁用会保留站点。

### Verification / 验证边界

Run `orca plugin validate . --json`, `orca plugin check . --json` and `orca plugin test . --json`. The review build has been exercised with a worker harness, real P3 sites, Chromium and the OpenCode CLI with an isolated synthetic model. Desktop installation, native bot registration and live model calls still require an authorized desktop acceptance run. The previous release remains available at [v1.0.1](https://github.com/LeonKou/orca-software-factory/releases/tag/v1.0.1).

本版已在隔离宿主测试框架中运行真实 P3、Chromium 和 OpenCode CLI，模型回复使用隔离测试服务。桌面安装卸载、真实原生 Bot 和在线模型仍需在获准的桌面环境验收。
