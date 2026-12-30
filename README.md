# Software Factory · 软件工厂

Import a local Git project, freeze a task contract, assign work to your agents and review the evidence before delivery. The board and Snapshot HUD read your factory’s task database and generated reports. A new site starts with zero projects, tasks and bound bots.

导入本地 Git 项目，冻结任务合同，绑定智能体，核对独立审查与验收证据后交付。看板读取任务库，快照读取工厂生成的报告。新站点从空项目、空任务和未绑定角色开始。

![Freshly initialized factory with zero projects · 工厂首次启动](images/board.png)

## Install and update / 安装与更新

1. Open **Settings → Plugins** in Orca Desktop, search for **Software Factory** and select **leonkou.software-factory** from the community catalog. Review the requested access and enable it. If the community listing is still syncing, you can add this repository as a catalog source under **⋯ → Catalog sources** using Git URL `https://github.com/LeonKou/orca-software-factory.git` and ref `main`. Install from that catalog to receive its pinned releases.
2. Keep **Update plugins automatically** enabled. Orca checks enabled catalog installs at startup and every six hours. Community and custom releases have a 12-hour hold from first discovery. The first upgrade from 1.x requires review for the new panel, status item, storage, workspace and terminal access. Subsequent releases from the same source with unchanged access can update automatically. Orca keeps each installation on its chosen catalog. Git and folder installations use **Update** manually. Back up managed data before changing installation sources. [Orca update policy](https://github.com/stablyai/orca/blob/main/docs/reference/plugin-authoring.md)
3. Enabling the plugin initializes the managed runtime offline. On compatible updates the worker backs up the managed site and exchanges the verified runtime under an exclusive lock. Active leases, running agents, incompatible data and failed checks block replacement. Open **Setup** to retry after the blocker clears. The worker respects a stopped site and an explicit rollback.

在 **设置 → 插件** 搜索 **软件工厂**，选择社区目录中的 **leonkou.software-factory**，核对权限并启用。社区同步期间可在 **目录源** 添加上面的 Git 地址及 main 分支，再从该目录安装。保留 **自动更新插件** 开关。Orca 在启动时和每 6 小时检查，社区与自定义目录版本从首次发现起等待 12 小时。1.x 首次升级涉及新增权限，需要在插件页确认。后续同源同权限版本由 Orca 自动更新。直接 Git 或目录文件夹安装需手动更新。切换来源前先导出所需数据，卸载会清除托管站点。

首次启用会离线建立工厂。兼容的托管版本更新会先创建备份，在无活动任务租约、执行实例或班次时原子替换。保留停派状态和手动回滚选择。阻塞解除后可在 **安装与接入** 重试。

### Runtime / 运行环境

1. Core initialization uses Linux x86-64, /usr/bin/python3 (3.9+), SQLite JSON1, timezone data, a writable local filesystem and the host's Orca plugin service. Project registration needs Git. Execution requires bubblewrap with working namespaces and the Linux tool layout. Code upgrades and restores use renameat2. Browser verification needs Node.js and the optional tools below. Windows and macOS support the snapshot viewer. Execution runs on the local Linux host.
2. Open **Setup → Install verified browser tools** to review the list, choose **Download from official sources** and confirm, or select an absolute directory of approved copies laid out as in the tool lock. The worker checks six pinned downloads and each of 127 selected files before activation. It processes no package install scripts. Only the dedicated plugin data directory receives the tools. Allow about 211 MB for the downloads and 388 MB for the verified set, plus workspace, recording and backup space. For prerequisites outside the plugin, use the linked publisher instructions in **Official sources and licenses** and retry setup. [Tool lock](runtime/payload/dependencies.lock.json) · [Sources and archive digests](toolchain.py)

在 **安装与接入** 中查看环境、按需安装验证工具或接入已有站点。核心使用 Linux x64、Python 3.9+、SQLite JSON1 与时区数据。项目执行另需 Git、bubblewrap 隔离能力。界面验收另需 Node.js 和下列工具。安装器只写插件数据区，系统依赖由用户按官方说明安装。Windows 和 macOS 可用快照查看器。

### Optional third-party tools / 按需获取的第三方工具

| Component | Upstream terms and version |
| --- | --- |
| Playwright Core | 1.66.0, Apache-2.0 and package notices. [Microsoft](https://github.com/microsoft/playwright) |
| Chrome Headless Shell | Chrome for Testing 160.0.8195.19, Linux x64. Review Google Chrome terms and the included component licenses. [Terms](https://www.google.com/chrome/terms/) |
| Playwright recorder | FFmpeg revision 1013 with LGPL v2.1 notice. [Browser downloads](https://playwright.dev/docs/browsers) |
| Verification decoder | FFmpeg 7.0.2 via imageio-ffmpeg 0.6.0. The wrapper uses BSD terms and the pinned static FFmpeg build reports GPL v3 or later. [PyPI](https://pypi.org/project/imageio-ffmpeg/0.6.0/) · [FFmpeg](https://ffmpeg.org/legal.html) |
| CJK font | Noto Sans CJK SC Regular from notofonts, SIL OFL 1.1. [License](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |
| Fault exploration | Bombadil 0.9.0, MIT. [Release](https://github.com/antithesishq/bombadil/releases/tag/v0.9.0) |

The repository distributes the plugin's own source and checksum metadata. Third-party tool binaries come directly from their publishers or a user-selected local directory. Downloads require review and confirmation. The downloader accepts only the fixed URLs in the source and GitHub's HTTPS release-asset redirect. The plugin makes no analytics calls.

### Run a workflow / 操作流程

- **Delivery board** follows committed task events by database and sequence number. It resumes after reconnecting and leaves a missing actor blank. Open **Snapshot HUD** to read the latest generated report.
- **Agents & skills** discovers enabled local bots by registry identity, unique role names and skill digests. Review the proposed matches. For missing roles, paste only the missing offers into an Orca bot chat and accept each creation card personally. A binding checks all 12 unique identities and is fixed per site. Exact existing skills are reused. For a known earlier role skill or a new role with no skill, the runtime supplies its verified skill with the task. Conflicting files block binding. Bot home files are only changed if you explicitly save a skill through the desktop dialog. The native adapter checks Orca CLI 1.4.326. The Codex executor also requires Codex CLI 0.173.0. With an authorized run, send a read-only challenge to the selected role and verify its reply. The check validates the run, chat owner, thread, delivery times and a fresh challenge. Repeating the same run, role and identity reuses its receipt. Start a new authorized run for a new check. **Ask selected bot** is a separate project request which includes project context.
- **OpenCode** is an alternative binding on a fresh site. A pre-existing OpenCode 1.x CLI and an available model are required. For a local OpenAI-compatible endpoint at `http://127.0.0.1:11434/v1` enter `local/MODEL_ID`. Each request gets a dedicated role agent, isolated data directories, tool-deny permissions, a deadline and a correlated receipt. Verify model availability separately. Model requests can send project context to the chosen provider and incur costs.
- **Import project** clones a local Git repository's committed branch into plugin storage and runs registration and audit. Use **New task** to load a P3 contract JSON. P3 supports scoped single-file CLI and offline HTML workflows. In a task, choose **Dispatch & review**. Native execution requires an authorized Orca run ID and a separate **Collect reply** for the builder and reviewer. Inspect review findings, verification JSON and recordings. Rework returns to the board. A handoff requires all nine gates. Save the patch and notes from its task before removing the plugin.
- **Decisions** opens a local Factory terminal after confirmation. Switch to it and manually confirm the operation and ID. Merging is an owner action. Recording a merge requires time-limited approval, verified parentage, the accepted tree and the commit at the managed repository’s HEAD. Squash merges also require a linked, verified PR. The plugin never types owner approval or pushes changes to your original repository.
- **Setup → Attach read-only** connects an existing compatible factory root with a task database. **Snapshot HUD** also supports v1 HTML dashboards through the **Factory directory** setting. Generate or refresh an external snapshot with `./ai-org dashboard`. For a managed transfer, register the same project and base tree first, stop dispatch, inspect a P3 logical export, review its SHA-256 and import it. Contracts require fresh approval. Undo is available before further writes.

在 **智能体与技能** 核对现有角色。通过 Bot 聊天只为缺失的角色提议创建，由本人逐张确认。选择 12 个唯一身份后核验绑定，已有同版技能直接复用，新角色及已知旧版角色技能由请求包携带。未知冲突会阻止绑定。选择角色及已授权运行编号后可发起、核对只读随机挑战。原生问答验证与任务派工独立。正式任务先导入 Git 项目，在 **新建任务** 中启动工作流，按项目内证据推进或记录阻塞，再冻结合同、派工、复审、核对录像和异常测试、申请审批并保存交付件。审批需本人在本地终端输入。

### Project worktrees and role practices / 项目工作树与角色方法

Open **Import project → Project worktrees** to discover the local Orca roots. Use a registered primary GitHub checkout with an origin tracking its actual default branch, the Orca CLI, Git and authenticated GitHub CLI. Register the checkout if needed, import it, enqueue a contract and select the task. **Create** records an intent before asking Orca for a worktree. Retry after an interrupted call to reconcile it. **Link** records an existing tree as user-owned. Check the repository and close any active shells before proceeding.

**Prepare** fast-forwards a factory-created task branch to the exact local handoff revision. Push that branch with its upstream yourself. **Submit** checks it and returns a comparison URL for opening a PR. Enter the PR number and check its independent approval and successful checks. **Merge** requests a time-limited owner decision. Confirm in Decisions and repeat to get the GitHub handoff URL. The owner performs remote operations. A changed base or candidate requires a new validated contract and review. **Sync** verifies the merged PR, parent commits and accepted tree, fast-forwards the primary checkout, then requests approval to record the merge. Confirm and record its SHA in task details. Archive once dependent work is complete. Preview cleanup and confirm the exact digest through Decisions before removing a factory-created worktree. The local branch stays in Git. Remote deletion has its own approval and owner handoff. The removal path requires local Orca 1.4.326 and a verifiable, idle, unprotected worktree.

Use **Import or refresh** with the same project ID and path to fast-forward an idle, clean copy on the same branch. Complete open workflows and finish or cancel outstanding tasks before advancing the baseline. For a cancelled or failed task, **Release claim and keep files** requests approval to release its claim and retain the worktree and branches. Repeat the operation after approval. Active work, dependents and unpublished changes block release.

If the default branch advances before the PR merges, update the primary checkout and choose **Withdraw unmerged handoff** in task details. For a local task with no linked worktree, the task ID is sufficient. Confirm the old and new revisions and the candidate evidence in Decisions, then repeat the operation. Refresh the project and freeze a new task ID against the new base. A stopped creation request requires a vacancy check. An unresolved request keeps its reservation until the host can account for the original request or worktree.

If **Sync** stops, check **History** for the actual branch positions in `ade.sync-partial`. Resolve file conflicts locally. Retry **Sync** to recheck the hosted reviews, checks and local evidence. Approve the updated evidence if prompted before continuing to registration.

If both checkouts advanced and the patch or notes disappeared, retry **Sync**. It verifies the repositories, branches, merge and hosted evidence, runs verification on the frozen candidate and rebuilds the delivery files. Review the new evidence in **Decisions**, repeat **Sync** after approval, then approve registration separately. A retry also restores missing task and approval files from committed records. Inspect any staged changes before retrying an interrupted Git write.

A failed check after sync puts the task in **Post-merge recheck failed**. Retry the failed review or verification, then sync again to renew the evidence and request registration. To start separate repair work instead, obtain owner approval under **Release claim and keep files**. The factory keeps the merge facts, cancels the old registration and releases the claim. Freeze a new repair task on the current baseline.

After a passing re-review or verification, export the updated notes. **Prepare handoff** rebuilds missing or stale notes. Before merging, resubmit changed evidence and request a fresh handoff. After a remote merge, use **Sync** directly. If the evidence changed or the prior grant expired, inspect the reconfirmation in **Decisions**, approve it and retry **Sync**. Registration needs separate approval. After registration, if the primary checkout has advanced with the default branch, **Sync** verifies ancestry and refreshes the cleanup baseline. Generate a new preview before removal.

**Agents & skills → Reference skills** previews a trusted local directory or ZIP on the execution host. Review a named SKILL.md in full. Choose role IDs and a literal trigger phrase, check the license and model sharing, then confirm. Only a match in the original contract goal or direct user question for an authorized role sends the selected text to the configured model. The same named version from the same source must match its retained digest. The importer ignores scripts, assets and companion files, excludes Magpie session packages, and rejects unsafe paths, undeclared execution permissions and conflicting revisions. Unknown licensing needs the owner's local rights review. Use **Installed**, **Restore previous** and **Remove skill** to manage site-owned copies. A backup can still contain prior versions. The roles, methods and improvement workflows share a [versioned practice](runtime/payload/organization/config/practice.json). Run a capability check after an upgrade.

The same commands are available from the managed live directory. Run `./ai-org capability-report` or supply a JSON object on stdin to `./ai-org ade inventory`, `./ai-org ade history` (task), `./ai-org library preview` (absolute path, optional name) or `./ai-org library match` (role and goal).

在 **导入项目 → 项目工作树** 核对本机登记、真实默认分支和任务，创建或关联受管树。通过本地交付门禁后快进至候选，自行推送并通过对比链接开 PR。核验独审、CI 与主人审批后由主人在 GitHub 完成合并。同步时核对双亲或压缩合并及文件树，再审批登记，解除依赖后归档。清理须先预览，仅移除工厂创建的空闲工作树，保留本地分支，远端删支另行申请。外部业务仓库和工作树由用户管理，卸载前按需导出审计与归档记录。

使用相同项目编号和路径点击 **导入或刷新**，可快进同分支的干净托管副本。先完成进行中的工作流，并完成或取消在途任务。取消或失败后可申请放弃认领，审批后重复操作，保留工作树与分支。占用、依赖或未推送改动都会阻止释放。

PR 合并前主干先行时，先同步主检出，再从任务详情选 **撤回未合并交接**。尚未关联工作树的本地任务只需任务编号。在决策中心核对新旧基线、候选和工件，批准后重复操作。刷新项目，以新编号重新冻结合同和验收。建树已明确终止时先核实分支与工作树空缺。结果未知时保留认领，重试核对原请求或迟到实例。

同步中断后，在操作历史的 `ade.sync-partial` 中核对各分支实际位置。遇到文件冲突请先保全本地内容，再重试同步。系统会复核托管评审、检查和交接工件，证据变更后按提示补确认，再单独审批登记。

两棵树均已前移但补丁或清单丢失时，重试 **验明合并并同步**。系统核实仓库、分支、合并结果和平台证据，从冻结候选重新验收并生成交接文件。在决策中心补确认后再次同步，再单独审批登记。重试会从已提交记录恢复任务与审批文件。Git 写入中断时先核对暂存内容和归属。

出现 **合并后复核失败** 时，重跑失败的审查或验收，再同步补确认并单独审批登记。需要另建修复任务时，经批准执行 **解除认领并保留文件**，保留合并事实和审批链，在最新基线上冻结修复任务。

复审或复验通过后请重新导出交接记录，旧清单可用 **准备交接** 重建。合并前工件变化需要重新提审和批准。远端已合并时直接执行 **验明合并并同步**，按提示补确认后重试，再单独审批登记。登记后主检出随主干前进时，重新同步核对祖先关系，并重新预览清理范围。

在 **智能体与技能 → 本地参考技能** 预览目录或 ZIP，按名称核对正文、权利、依赖与共享范围，再选择角色和触发词。只保存选定的 SKILL.md，仅当获准角色的原始合同目标或用户问题命中时，才将参考文本送入所选模型。同源同名的非空版本须与保留的历史摘要一致。可核验匹配、回退及移除，更新后可检查角色与工具覆盖。

### Storage, recovery and permissions / 恢复与卸载

The worker runs under your account. It uses settings and storage for the site and locale, workspace access to identify a local approval target and terminal permission to open the approval command. The installed engine, cloned projects, database, receipts, temporary files and local recovery copies live under Orca's `plugins-data/<plugin-key>/factory`. **Maintenance** stops dispatch, checks health, recovers leases and manages named backups, upgrades and rollback. Stop dispatch before manual upgrades and restores. A rolled-back older engine requires a compatible version or another verified upgrade. Keep the original installation source and export any needed handoff or backup outside that directory before uninstalling.

Orca's standard uninstall removes the installed code and its plugin data. Disable stops the worker while retaining data. Orca supplies no dedicated plugin uninstall callback. User-created bots, exported skills, external projects, existing installations, chosen output files, model accounts and installer downloads remain user-owned. Remove a bot or saved skill separately only if you created it for this site and have no further use for it.

**维护与恢复** 支持停派、健康检查、租约恢复、命名快照、升级与回滚。标准卸载会删除插件代码和托管数据，包括克隆、任务库和内部备份。请提前保存所需交付件和备份。外部项目、已接入实例、用户单独创建的 Bot、另存的技能与安装包由用户管理。禁用会保留站点。

### Verification / 验证

Run `orca plugin validate . --json`, `orca plugin check . --json` and `orca plugin test . --json`. For a release, first commit the version on main, then publish its matching vX.Y.Z tag and GitHub Release. The catalog workflow pins the tagged commit and its exact Orca content hash, preserves earlier versions and refuses mismatched or reused tags. The community catalog independently indexes new tags on repositories with the orca-plugin topic.

![Factory snapshot after initial setup · 工厂初始快照](images/snapshot.png)
