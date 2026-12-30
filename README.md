<p align="center">
  <a href="https://orca.dev/plugins/leonkou/orca-software-factory"><img src="images/software-factory.png" width="100%" alt="Software Factory for Orca — From task to reviewed patch."></a>
</p>

<p align="center">
  <a href="https://orca.dev/plugins/leonkou/orca-software-factory"><img alt="Install in Orca" src="https://img.shields.io/badge/Orca-Install-5b53e8?style=flat-square"></a>
  <a href="https://github.com/LeonKou/orca-software-factory/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/LeonKou/orca-software-factory?style=flat-square&amp;label=release&amp;color=00b8a9"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/LeonKou/orca-software-factory?style=flat-square&amp;color=2589df"></a>
</p>

<p align="center">
  <a href="README.zh-CN.md">简体中文</a> &nbsp; | &nbsp; <a href="https://orca.dev/plugins/leonkou/orca-software-factory"><strong>Install in Orca</strong></a> · <a href="#quickstart">Quickstart</a>
</p>

**Software Factory** turns a task in Orca into a tested Git patch. One AI agent writes the code, another reviews it, and the factory runs your acceptance tests against the same commit. **You decide what merges.**

![Task TALLY-106 goes from development to review, back for rework, through verification and into the approval queue.](images/task-replay.gif)

*Time-compressed replay of recorded events from an isolated integration test.*

## What sent TALLY-106 back?

The task allowed changes to one file, `cli.py`. We deliberately left an extra untracked file in the working tree. The scope check caught it before independent review. After we removed it and dispatched again, the new commit passed review and all [nine delivery checks](#inside-the-factory). The board stopped at **Approval**.

<details>
<summary><strong>Inspect the four CLI checks and the resulting handoff</strong></summary>

The task was to add two unsigned integers and optionally save the result. The verifier ran the candidate in a Linux sandbox.

| Case | Arguments | Observed result |
| --- | --- | --- |
| Normal input | `2 3` | Printed `5` and a newline |
| Invalid input | `-1 3` | Exited with code 2, error on stderr, empty stdout |
| Persistence | `--save 12 18` | Printed `30` and wrote the same bytes to `sum.txt` |
| Regression | `0 0002` | Printed `2` and a newline |

Attempt 2 produced `change.patch` and `notes.json` for revision `0bca5d8`. The notes identify the base commit, patch digest, review, test evidence and rollback path. The task ended in `READY_FOR_HANDOFF`.

[Read the CLI verifier](runtime/payload/organization/runtime/gates/driver.py) · [Inspect the nine checks](runtime/payload/organization/runtime/orchestrator/pipeline.py)

</details>

## Quickstart

Use **Orca Desktop 1.4.248+** with a **Linux x86-64** execution host. Windows and macOS support the Snapshot HUD viewer. The interface supports English, 简体中文, 日本語 and 한국어.

### 1. Install and connect an agent

In **Settings → Plugins**, search for **Software Factory**, select `leonkou.software-factory` and review its permissions. Enable the plugin and open **Setup**. It creates an empty factory offline. [Open the Orca listing](https://orca.dev/plugins/leonkou/orca-software-factory)

Check for `/usr/bin/python3` (3.9+), SQLite JSON1, timezone data, Git and bubblewrap with working namespaces. The runtime needs a writable local filesystem and the Orca plugin service. Upgrades and restores use `renameat2`. The CLI task below skips the browser downloads.

In **Agents & skills**, choose one setup for a fresh site. Model calls can share project context with your provider and incur charges.

- **Orca bots** — Select **Discover local bots**, check the 12 distinct role assignments, then **Verify & bind**. For missing roles, paste only the missing offers into an Orca bot chat and confirm each creation card. Native dispatch requires Orca CLI 1.4.326 and an authorized run ID. The Codex executor requires Codex CLI 0.173.0.
- **OpenCode** — Use an existing OpenCode 1.x CLI and an available model. For a local OpenAI-compatible service at `http://127.0.0.1:11434/v1`, enter `local/MODEL_ID` with your model ID. Verify the model is available before dispatch.

### 2. Give the factory a small Git project

Run this in a Linux shell. It creates a fresh repository and prints its absolute path.

```sh
repo=$(mktemp -d) || exit 1
git init -b main "$repo"
printf '%s\n' 'print("pending")' > "$repo/cli.py"
git -C "$repo" add cli.py
git -C "$repo" -c user.name=Example -c user.email=example@example.org commit -m "Start counter"
realpath "$repo"
```

Choose **Import project**. Enter `counter` as the project ID, paste the printed path and select **Clone & register**. The factory works on a managed copy of the committed branch. Your original checkout stays under your control.

### 3. Define what passes

Open **+ New task** and paste the JSON below. This contract limits edits to `cli.py`, sets a three-attempt budget and specifies the four checks from the replay.

<details>
<summary><strong>Copy the complete task contract for TALLY-001</strong></summary>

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

Select **Freeze & enqueue**. Open `TALLY-001` and choose **Dispatch & review**. For native dispatch, enter the authorized Orca run ID first, then use **Collect reply** separately for the builder and the reviewer as each reply arrives.

### 4. Inspect the patch

Open the task to read the review findings and verification results. If it returns for rework, check the recorded reason before dispatching again. Select **Check gates**. Once the task is ready for handoff, save **change.patch** and **notes.json**. To check the patch against your original checkout, substitute its saved path below.

```sh
git -C "$repo" apply --check /path/to/TALLY-001-change.patch
```

## Inside the factory

| What you control | What the factory checks |
| --- | --- |
| **Scope** | The frozen contract pins the base, allowed files, budget and required evidence. A stray file can send the task back. |
| **Review** | The reviewer works in a separate thread. A missing review or a P0/P1 finding blocks handoff. |
| **Acceptance** | The evidence must match the project, task, attempt, source, verifier and commit. Changing the code invalidates the earlier result. |
| **Delivery** | You get a patch and reviewable notes. The factory never pushes to the source repository. You perform the merge. |

The plugin includes [12 role skills](runtime/payload/organization/skills) and [15 workflows](runtime/payload/organization/config/routing.yaml) for work such as research, implementation, audit and recovery. Automated P3 verification covers **single-file Python CLIs** and **self-contained offline HTML**. For HTML, describe the expected user actions and outcomes. Inspect Playwright screenshots, traces and video, then explore unexpected behavior with Bombadil.

<details>
<summary><strong>Board, role binding and owner approval</strong></summary>

The **Delivery board** follows committed events and resumes by database and sequence number after a reconnect. **Snapshot HUD** reads the latest generated report. [Empty board](images/board.png) · [Initial snapshot](images/snapshot.png)

Orca discovery checks enabled bots, registry identities, unique role names and skill digests. The binding is fixed per site. Matching skills are reused. For a missing skill or a recognized earlier verifier skill, the request carries a verified copy. Conflicting files block binding. Saving a skill into a bot home requires a separate desktop confirmation.

Use an authorized run to send a read-only challenge. The receipt checks the run, chat owner, thread, timestamps and challenge. Repeating the same run, role and identity reuses the receipt. Start a fresh run to test again. **Ask selected bot** sends a separate request with project context. OpenCode uses role-specific agents with isolated data directories, tool-deny permissions, deadlines and correlated receipts.

**Decisions** opens a local Factory terminal after confirmation. Enter the operation and ID yourself. Recording a completed merge requires time-limited approval. The managed repository’s HEAD must match the merge commit, its two parents must match the base and candidate, and its tree must match the accepted tree.

</details>

<details>
<summary><strong>Browser verification tools, downloads and licenses</strong></summary>

Install Node.js on the execution host. In **Setup → Install verified browser tools**, review the list and confirm **Download from official sources**, or choose an absolute directory of approved files matching the lock. Allow about 211 MB for downloads and 388 MB for the verified set, plus recordings, workspaces and backups.

The worker verifies six pinned downloads and 127 selected files before activation. It writes only to plugin storage and skips package install scripts. The repository contains checksum metadata. Binaries come from publishers or your selected directory. The downloader permits fixed URLs and GitHub’s HTTPS release-asset redirect. [Tool lock](runtime/payload/dependencies.lock.json) · [Sources and digests](toolchain.py)

| Component | Upstream terms and version |
| --- | --- |
| Playwright Core | 1.66.0, Apache-2.0 and package notices. [Microsoft](https://github.com/microsoft/playwright) |
| Chrome Headless Shell | Chrome for Testing 160.0.8195.19, Linux x64. Review Google Chrome terms and the included component licenses. [Terms](https://www.google.com/chrome/terms/) |
| Playwright recorder | FFmpeg revision 1013 with LGPL v2.1 notice. [Browser downloads](https://playwright.dev/docs/browsers) |
| Verification decoder | FFmpeg 7.0.2 via imageio-ffmpeg 0.6.0. The wrapper uses BSD terms and the pinned static FFmpeg build reports GPL v3 or later. [PyPI](https://pypi.org/project/imageio-ffmpeg/0.6.0/) · [FFmpeg](https://ffmpeg.org/legal.html) |
| CJK font | Noto Sans CJK SC Regular from notofonts, SIL OFL 1.1. [License](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |
| Fault exploration | Bombadil 0.9.0, MIT. [Release](https://github.com/antithesishq/bombadil/releases/tag/v0.9.0) |

</details>

<details>
<summary><strong>Updates, existing factories and recovery</strong></summary>

- **Catalog installs.** Enable **Update plugins automatically**. Orca checks at startup and every six hours. Community and custom releases wait 12 hours from first discovery. Upgrading from 1.x requires confirmation of new permissions. Later releases from the same source with unchanged access can update automatically. Direct Git and folder installs use **Update** manually. [Orca update policy](https://github.com/stablyai/orca/blob/main/docs/reference/plugin-authoring.md)
- **Custom catalog.** In **⋯ → Catalog sources**, add `https://github.com/LeonKou/orca-software-factory.git` at `main` and install from that catalog. Each installation follows its chosen catalog. Export needed data before switching sources.
- **Maintenance.** Stop dispatch before manual upgrades or restores. Check health, recover expired leases and create named backups here. Compatible upgrades back up the site and swap the verified runtime under an exclusive lock. Active work, incompatible data or a failed check block replacement. Clear the cause and retry in **Setup**. The worker respects a stopped site and an explicit rollback. A rolled-back engine needs a compatible plugin or a verified upgrade.
- **Existing factory.** Use **Setup → Attach read-only** for a compatible root with a task database. For a v1 HTML dashboard, set **Factory directory** and run `./ai-org dashboard` to refresh the snapshot.
- **Transfer.** Register a clean copy with the same project ID and base tree, stop dispatch, inspect the P3 logical export and verify its SHA-256 before importing. Approve imported contracts again. You can undo the import before further writes.

</details>

<details>
<summary><strong>Permissions, data and uninstall</strong></summary>

The worker runs under your account. It uses settings and storage for the site and language, workspace access to identify an approval target, and terminal access to open the approval command. The plugin makes no analytics calls. [Plugin manifest](orca-plugin.json)

**Disable** stops the worker and retains data. **Uninstall** removes the installed code and `plugins-data/<plugin-key>/factory`, including managed clones, the database, receipts, temporary files and internal backups. Save handoffs and backups outside that directory first. Orca provides no dedicated uninstall callback. External repositories, attached factories, user-created bots, separately saved skills, exported files, accounts and installer downloads remain yours to manage.

</details>

## Contributing

Found a patch that passed when it should have failed? [Open an issue](https://github.com/LeonKou/orca-software-factory/issues/new) with a minimal, sanitized contract, your environment, the expected outcome and the observed result. A reproducible failure makes a great regression test.

Run the plugin checks from the repository root before [opening a pull request](https://github.com/LeonKou/orca-software-factory/pulls).

```sh
orca plugin validate . --json
orca plugin check . --json
orca plugin test . --json
```

<details>
<summary>Release process for maintainers</summary>

Commit the version on `main` and publish the matching `vX.Y.Z` tag and GitHub Release. The catalog workflow pins the tagged commit and its exact Orca content hash, retains older versions and rejects mismatched or reused tags. The community catalog independently indexes new tags for repositories with the `orca-plugin` topic.

</details>

[MIT License](LICENSE) · [Releases](https://github.com/LeonKou/orca-software-factory/releases) · [Install in Orca](https://orca.dev/plugins/leonkou/orca-software-factory)
