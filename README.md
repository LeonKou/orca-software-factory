# Software Factory HUD · 软件工厂

**[▶ 观看完整演示 · Watch the 17-second demo](https://leonkou.github.io/orca-software-factory/)**　[MP4](https://leonkou.github.io/orca-software-factory/HUD-demo.mp4) · [WebM](https://leonkou.github.io/orca-software-factory/HUD-demo.webm)

[![并发光标更新项目状态与指标，点击播放完整视频 · Watch the full Software Factory HUD demo](images/hud-preview.gif)](https://leonkou.github.io/orca-software-factory/)

录制使用合成样例。完整视频展示并发光标、指标变化、质量详情和停止后恢复快照。

Recorded with synthetic data. Watch concurrent cursors update the dashboard, open quality details and restore the original snapshot.

A Chinese-language tactical command panel for Orca. Inspect projects, agent verification, delivery queues, decisions, evidence, knowledge, improvement proposals, reports and settings. Open **index.html** directly in a modern browser for the offline sample. Press **启动演示** to animate two to four updates every 1.35–1.95 seconds. Press **停止演示** to restore the snapshot.

面向 Orca 的研发组织本地控制台。下载后双击 **index.html** 即可浏览合成样例。点击 **启动演示**，并发光标将操作概览、质量指标、组织与项目状态。点击 **停止演示** 恢复原值。演示数据只存在于当前页面内存中。

## Install · 安装

Requires Orca Desktop 1.4.246 or later with plugin support. In Settings → Plugins, search for **Software Factory HUD**, **软件工厂** or **leonkou.software-factory** in the community catalog. For a direct install, run the command below and review Orca's approval prompt. Open the layers icon in the right sidebar.

在支持插件的 Orca 桌面版中，可在设置 → 插件搜索上述名称。也可以直接执行以下命令，核对发布者和权限后按本机提示确认，从右侧栏打开软件工厂。

`orca plugin install LeonKou/orca-software-factory@v1.0.1 --json`

To add this repository as a custom catalog, run `orca plugin catalog add LeonKou/orca-software-factory --ref main --json`, review the source and follow the confirmation shown by Orca. Then search in Plugins. 自定义目录与 Git 安装任选一种。请按本机返回的指纹确认。

## Local factory · 本机接入

1. In an existing HUD-compatible factory run `./ai-org dashboard`. 在已接入 HUD 模板的软件工厂根目录生成只读快照。
2. In plugin settings set **Factory directory** to that trusted absolute directory. 将工厂根目录的绝对路径填入插件设置，留空使用样例。The panel reads `dashboard/index.html` there and checks for regenerated snapshots every five seconds while visible. Click refresh to re-read. Refreshing the standalone page reloads the file.
3. To try a local connection with synthetic data, copy this repository's `index.html` to `dashboard/index.html` under an empty test directory and select that directory. 使用空测试目录和合成快照也可验证接入。

The public package contains the viewer and synthetic examples. Bring your own factory runtime and data. The HTML contract is illustrated by the sample's `main[data-snapshot]`, ten sections and stable `data-key` attributes on metrics, folds and projects. Keep the markup and replace the text with escaped local values. The first five cards are project count, verified/total agents, active leases, handoffs and decisions. The two folds show quality and organization state. Project rows use a stable project key, stack, delivery fraction, timestamp and status. All times are displayed as supplied in Shanghai time.

公开包提供查看器与合成示例，工厂运行时和真实数据由本机提供。可参照示例中的十个分区制作兼容快照。保留结构和稳定标识，替换并转义业务文本。工厂更新后再次生成快照，插件将比较变化并播放动画。审批、调度和交付仍通过工厂原有授权入口执行。

## Access · 权限

Orca runs the Node worker under your account with full host access. It uses `settings:own` to read one path. Its code reads the selected snapshot (up to 16 MiB) and requested linked reports and project evidence (up to 32 MiB each). It checks paths against the configured directory and streams bounded chunks. JSON, PNG and WebM have in-panel previews. ZIP and BIN files use Orca's save dialog on supported desktops. The plugin makes no network calls, executes no factory commands and collects no telemetry. Native HTML, CSS, JavaScript and Node built-ins only.

Orca 以当前账户权限运行受信任的 Node 工作进程。插件读取自身设置中的目录，只读加载快照及其关联的报告和证据。单份快照上限 16 MiB，单个附件 32 MiB。可预览 JSON、图片、录像，ZIP 和 BIN 通过桌面端另存为。页面使用原生 HTML、CSS 和 JavaScript，零构建依赖。

## Verification · 验证

- `orca plugin validate . --json`
- `orca plugin check . --json`
- `orca plugin test . --json`

The tests use temporary synthetic files. View **index.html** to exercise the HTML frame in a browser. 测试使用临时合成数据。界面可直接在浏览器中验证。

![Parallel cursor simulator running on synthetic data](images/demo.png)
