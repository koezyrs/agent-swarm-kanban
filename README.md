# Agent Swarm

A personal orchestrator for a team of AI coding agents working on Unity games and web projects.

Agent Swarm does not call model APIs itself. It launches the official CLIs (`claude`, `codex`, `antigravity`/`gemini`, `copilot`) as agents through [Orca](https://onorca.dev), tracks tasks on a Kanban board, and drives each task through **plan → implement → CI → cross-vendor review → your approval**. Agents never merge: only you do. A mobile-first web app (installable as a PWA) is the control panel.

## Requirements

- Windows 10/11
- [Orca](https://onorca.dev)
- Git and Git LFS
- [`glab`](https://gitlab.com/gitlab-org/cli), logged in to your GitLab server (`glab auth login`)
- At least one agent CLI, logged in: Claude Code, Codex, Antigravity/Gemini or Copilot. Cross-vendor review needs two different vendors.
- Unity Hub and the editor versions your projects use (Unity projects only)

## Install

Download `AgentSwarm-Setup-<version>.exe` from [Releases](https://github.com/koezyrs/agent-swarm-kanban/releases) and run it. It installs for your user only (no admin rights) into `%LOCALAPPDATA%\Programs\AgentSwarm`, with Python included, and adds a desktop icon. Windows SmartScreen may warn because the installer is not signed: choose **More info → Run anyway**.

The first start opens a getting-started page that checks the tools above and helps you add agents and a project. The `hq` command (`hq doctor`, `hq status`, `hq import-data`) is added to PATH unless you untick it.

To build the installer yourself: `.\scriptsuild-installer.ps1` (needs Python of the bundled minor version, pnpm, and downloads Inno Setup into `.tools\` when it is missing).

## Run from source

```powershell
pip install -e .[dev]
cd web; pnpm install; pnpm build; cd ..
.\scripts\start-server.ps1          # http://127.0.0.1:8787
```

Run `.\hq.ps1 doctor` to check the tools above, and `.\hq.ps1 --help` for the CLI.

### Desktop app

```powershell
pip install -e .[desktop]
.\scripts\start-desktop.ps1
```

It opens Agent Swarm in its own window with an icon in the Windows tray. Closing the window keeps the agents running; use **Thoát** in the tray menu to stop. The tray menu can also pause the agents and start Agent Swarm with Windows. Opening it again shows the same window, and it never starts a second server for the same data.

## Where things live

| Folder | What | Notes |
|---|---|---|
| App folder | `engine/`, `prompts/`, `config/defaults/`, `web/dist` | Replaced by updates |
| Home folder | `config/`, `data/`, `projects/`, edited `prompts/` | Never touched by updates |

From a git checkout, the home folder is the checkout itself. An installed copy uses `%LOCALAPPDATA%\AgentSwarm\home`. Set `AGENT_SWARM_HOME` to use another folder.

- `config/providers.yaml`, `projects.yaml`, `machines.yaml`: your agent subscriptions, projects and worker PCs. Edit them in the web app.
- `config/roles.yaml`, `workflows.yaml`: copied from `config/defaults/` on first run.
- `config/studio.yaml` (optional): team defaults such as your GitLab host. See `config/studio.example.yaml`.
- `projects/<slug>/AGENTS.override.md` (optional): extra rules for one project, kept out of the project's repo.
- A prompt you edit in the web app is saved to your home folder and takes priority over the built-in one.

### Moving from a git checkout to an installed copy

Stop the old server, then:

```powershell
hq import-data <old folder>
```

It copies config, data, project rules and edited prompts, and rewrites the database paths.

## Phone access

`scripts/setup-tailscale.ps1` serves the app over HTTPS on your Tailscale network. Open that URL on your phone and choose **Add to Home Screen**.

## Development

```powershell
python -m pytest                    # Python tests
cd web; pnpm dev                    # Vite on :5173, proxies /api to :8787
cd web; pnpm build                  # type check + build
```

## Releasing

1. Push a tag: `git tag v0.2.0 && git push origin v0.2.0`.
2. The **Release** workflow tests, builds `AgentSwarm-Setup-0.2.0.exe` and publishes it as a GitHub Release (the tag sets the app version).
3. Installed copies check for a new release a few seconds after they start and then every 6 hours. A **Bản mới** badge appears in the web app and an item in the tray menu; one click downloads the setup, checks its SHA-256, closes the app, installs silently and opens it again. Agents running in Orca keep running.

"Run workflow" on the Release workflow builds the installer as an artifact without publishing. A copy run from a git checkout never updates itself (use `git pull`); it only shows the badge with a link to the release page.

## License

MIT
