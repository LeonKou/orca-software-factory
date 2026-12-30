# Software Factory HUD · 软件工厂

**[▶ 观看完整演示 · Watch the 17-second demo](https://leonkou.github.io/orca-software-factory/)**　[MP4](https://leonkou.github.io/orca-software-factory/HUD-demo.mp4) · [WebM](https://leonkou.github.io/orca-software-factory/HUD-demo.webm)

[![并发光标更新项目状态与指标，点击播放完整视频 · Watch the full Software Factory HUD demo](images/hud-preview.gif)](https://leonkou.github.io/orca-software-factory/)

录制使用合成样例。完整视频展示并发光标、指标变化、质量详情和停止后恢复快照。

Recorded with synthetic data. Watch concurrent cursors update the dashboard, open quality details and restore the original snapshot.

## Factory 2.1 · Review branch / 审查分支

The plugin includes the Linux factory runtime, database initialization, 12 role skills, 59 registered commands, 15 workflows, CLI and UI verification drivers, and two isolated UI examples. The video above showcases the original Snapshot HUD. The existing catalog release v1.0.1 is the viewer. Use the review branch below for the factory.

本分支内置工厂运行时、数据库初始化、12 份角色技能、59 个注册命令、15 个工作流、验证驱动及两个隔离 UI 示例。页首视频来自原快照控制台。现有商店稳定版 v1.0.1 提供快照查看，完整工厂请使用本审查分支。

### Install from Orca / 从 Orca 安装

1. In a plugin-enabled Orca Desktop (manifest minimum 1.4.248), select **Settings → Plugins → Install from Git**. Use the repository branch URL below. Review the publisher, code, permissions and installed revision before approving. The official CLI equivalent is `orca plugin install LeonKou/orca-software-factory@feature/factory-installer --json`. Follow the prompt for the specific fingerprint. [Review branch](https://github.com/LeonKou/orca-software-factory/tree/feature/factory-installer)
2. Enabling the resident worker initializes a managed site offline. It checks the host profile and installation hash, verifies all runtime files, initializes an empty SQLite database, stages the roles and generates a dashboard. **Setup** reports detected dependencies and offers a retry. A prior managed P3 site requires a named backup and an explicit stopped upgrade. Attach an external site only through **Setup** or plugin settings.
3. Core initialization uses Linux x86-64, /usr/bin/python3 (3.9+), SQLite JSON1, timezone data, a writable local filesystem and the host's Orca plugin service. Project registration needs Git. Execution requires bubblewrap with working namespaces and the Linux tool layout. Code upgrades and restores use renameat2. Browser verification needs Node.js and the optional tools below. Windows and macOS support the snapshot viewer and offline demo. There is no remote execution relay in this branch.
4. Open **Setup → Install verified browser tools** to review the list, choose **Download from official sources** and confirm, or select an absolute directory of approved copies laid out as in the tool lock. The worker checks six pinned downloads and each of 127 selected files before activation. It processes no package install scripts. Only the dedicated plugin data directory receives the tools. Allow about 211 MB for the downloads and 388 MB for the verified set, plus workspace, recording and backup space. For prerequisites outside the plugin, use the linked publisher instructions in **Official sources and licenses** and retry setup. [Tool lock](runtime/payload/dependencies.lock.json) · [Sources and archive digests](toolchain.py)

在启用插件的 Orca Desktop 中，从 Git 安装上面的功能分支，核对权限及版本并批准。首次启用自动离线初始化，不需要工厂源目录或私有归档。在 **安装与接入** 中查看环境、按需安装验证工具或接入已有站点。核心使用 Linux x64、Python 3.9+、SQLite JSON1 与时区数据。项目执行另需 Git、bubblewrap 隔离能力。界面验收另需 Node.js 和下列工具。安装器只写插件数据区，系统依赖由用户按官方说明安装。Windows 和 macOS 可用快照及显式离线演示。

### Optional third-party tools / 按需获取的第三方工具

| Component | Upstream terms and version |
| --- | --- |
| Playwright Core | 1.66.0, Apache-2.0 and package notices. [Microsoft](https://github.com/microsoft/playwright) |
| Chrome Headless Shell | Chrome for Testing 160.0.8195.19, Linux x64. Review Google Chrome terms and the included component licenses. [Terms](https://www.google.com/chrome/terms/) |
| Playwright recorder | FFmpeg revision 1013 with LGPL v2.1 notice. [Browser downloads](https://playwright.dev/docs/browsers) |
| Verification decoder | FFmpeg 7.0.2 via imageio-ffmpeg 0.6.0. The wrapper and the compiled FFmpeg build have separate terms. [PyPI](https://pypi.org/project/imageio-ffmpeg/0.6.0/) · [FFmpeg](https://ffmpeg.org/legal.html) |
| CJK font | Noto Sans CJK SC Regular from notofonts, SIL OFL 1.1. [License](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |
| Fault exploration | Bombadil 0.9.0, MIT. [Release](https://github.com/antithesishq/bombadil/releases/tag/v0.9.0) |

The repository distributes the plugin's own source and checksum metadata. Third-party tool binaries come directly from their publishers or a user-selected local directory. Downloads require review and confirmation. The downloader accepts only the fixed URLs in the source and GitHub's HTTPS release-asset redirect. The plugin makes no analytics calls.

### Run a workflow / 操作流程

- **Setup → Run isolated acceptance** runs two examples with synthetic role replies, real browser actions, recordings, fault exploration and an independent review program. Open **Rehearsal** to inspect the separate database. Reset discards the rehearsal site. The normal board reads committed task events, follows a database-specific cursor, and catches up after reconnecting. A refreshed baseline and idle polls produce no artificial work. Only events with a recorded actor receive an actor cursor.
- **Agents & skills** discovers enabled local bots by registry identity, unique role names and skill digests. Review the proposed matches. For missing roles, paste only the missing offers into an Orca bot chat and accept each creation card personally. A binding checks all 12 unique identities and is fixed per site. Exact existing skills are reused. For a known earlier verifier skill or a new role with no skill, the runtime supplies its verified skill with the task. Conflicting files block binding. Bot home files are only changed if you explicitly save a skill through the desktop dialog. The native adapter checks Orca CLI 1.4.326. The Codex executor also requires Codex CLI 0.173.0. With an authorized run, send a read-only challenge to the selected role and verify its reply. The check validates the run, chat owner, thread, delivery times and a fresh challenge. Repeating the same run, role and identity reuses its receipt. Start a new authorized run for a new check. **Ask selected bot** is a separate project request which includes project context.
- **OpenCode** is an alternative binding on a fresh site. A pre-existing OpenCode 1.x CLI and an available model are required. For a local OpenAI-compatible endpoint at `http://127.0.0.1:11434/v1` enter `local/MODEL_ID`. Each request gets a dedicated role agent, isolated data directories, tool-deny permissions, a deadline and a correlated receipt. Verify model availability separately. Model requests can send project context to the chosen provider and incur costs.
- **Import project** clones a local Git repository's committed branch into plugin storage and runs registration and audit. Use **New task** to load a P3 contract JSON or create the isolated UI example. P3 supports scoped single-file CLI and offline HTML workflows. In a task, choose **Dispatch & review**. Native execution requires an authorized Orca run ID and a separate **Collect reply** for the builder and reviewer. Inspect review findings, verification JSON and recordings. Rework returns to the board. A handoff requires all nine gates. Save the patch and notes from its task before removing the plugin.
- **Decisions** opens a local Factory terminal after confirmation. Switch to it and manually confirm the operation and ID. Merging is an owner action. Recording an existing merge requires time-limited approval, the matching two parents, accepted tree and the commit at the managed repository's HEAD. The plugin never types owner approval or pushes changes to your original repository.
- **Setup → Attach read-only** connects an existing compatible factory root with a task database. **Snapshot HUD** also supports v1 HTML dashboards through the **Factory directory** setting. Generate or refresh an external snapshot with `./ai-org dashboard`. For a managed transfer, register the same project and base tree first, stop dispatch, inspect a P3 logical export, review its SHA-256 and import it. Contracts require fresh approval. Undo is available before further writes.

在 **智能体与技能** 核对现有角色。通过 Bot 聊天只为缺失的角色提议创建，由本人逐张确认。选择 12 个唯一身份后核验绑定，已有同版技能直接复用，新角色及已知旧版验收技能由请求包携带。未知冲突会阻止绑定。选择角色及已授权运行编号后可发起、核对只读随机挑战。原生问答验证与任务派工独立。正式任务先导入 Git 项目，在 **新建任务** 中启动工作流，按项目内证据推进或记录阻塞，再冻结合同、派工、复审、核对录像和异常测试、申请审批并保存交付件。审批需本人在本地终端输入。隔离验收使用合成角色，工厂实际生成 Git 候选、浏览器录像、异常测试和九项门禁记录。

### Storage, recovery and permissions / 恢复与卸载

The worker runs under your account. It uses settings and storage for the site and locale, workspace access to identify a local approval target and terminal permission to open the approval command. The installed engine, cloned projects, database, lab, receipts, temporary files and local recovery copies live under Orca's `plugins-data/<plugin-key>/factory`. **Maintenance** stops dispatch, checks health, recovers leases and manages named backups, upgrades and rollback. Stop dispatch before a version change. A rolled-back older engine requires a compatible version or another verified upgrade. Keep the original installation source and export any needed handoff or backup outside that directory before uninstalling.

Orca's standard uninstall removes the installed code and its plugin data. Disable stops the worker while retaining data. Orca supplies no dedicated plugin uninstall callback. User-created bots, exported skills, external projects, existing installations, chosen output files, model accounts and installer downloads remain user-owned. Remove a bot or saved skill separately only if you created it for this site and have no further use for it.

**维护与恢复** 支持停派、健康检查、租约恢复、命名快照、升级与回滚。标准卸载会删除插件代码和托管数据，包括克隆、任务库、验收站点和内部备份。请提前保存所需交付件和备份。外部项目、已接入实例、用户单独创建的 Bot、另存的技能与安装包由用户管理。禁用会保留站点。

### Verification / 验证边界

Run `orca plugin validate . --json`, `orca plugin check . --json` and `orca plugin test . --json`. Tests include offline initialization and repeat activation of the bundled runtime. The review build has been exercised with an isolated worker harness, real SQLite and browser workflows, and read-only challenge replies from 12 existing Orca bots. Desktop approval, new bot creation and desktop removal still require a separate acceptance run. The previous release remains available at [v1.0.1](https://github.com/LeonKou/orca-software-factory/releases/tag/v1.0.1).

隔离验证包含空目录冷启动、重复安装、工具校验、真实浏览器流程与 12 个已有 Orca Bot 的只读回执。桌面批准、真实创建新 Bot、桌面卸载仍需单独验收。
