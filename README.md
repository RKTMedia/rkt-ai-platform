# RKT AI Platform

[![Windows build and tests](https://github.com/RKTMedia/rkt-ai-platform/actions/workflows/windows.yml/badge.svg)](https://github.com/RKTMedia/rkt-ai-platform/actions/workflows/windows.yml)

**[Download Windows installers](https://github.com/RKTMedia/rkt-ai-platform/releases/latest)** · [Installation guide](docs/WINDOWS.md) · [Русский](README.ru.md)

[Releases](https://github.com/RKTMedia/rkt-ai-platform/releases) · [History](CHANGELOG.md) · [Git](https://github.com/RKTMedia/rkt-ai-platform/commits/main/) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/RKTMedia/rkt-ai-platform/issues/new/choose)

A self-hosted AI workspace for Windows: desktop chat, independent model endpoints, task orchestration, and optional media workflows. The platform is designed to run against services you operate; it does not include model weights or require a hosted RKT service.

**Source release:** Platform `3.6.24` · Client `3.6.66` · Server `3.6.57` · Agent `3.6.37`

## How we use Codex

The maintainer developed this platform with Codex throughout the project. For a release, Codex can inspect changes, run component tests, diagnose failed Windows builds and check installer hashes. A concrete example is the [bundled Agent fix](https://github.com/RKTMedia/rkt-ai-platform/commit/6e7f7cd94bc6aaf1fcb9ffc23b49177e28838020): installing Server in place attempted to copy files onto themselves.

In a headless workflow, Codex can coordinate work through the CLI and Server API, an Agent can execute tasks with a configured LLM, and an optional independent Supervisor can review the evidence. [Interfaces, examples and limits](docs/CODEX.md).

## Desktop tour

Client and Server use Russian on Russian-language systems and English elsewhere. Choose **Language / Язык → English** or **Русский**, then fully exit and reopen both applications. Set `RKT_UI_LANGUAGE=en` or `ru` to override the preference for a process, including Agent CLI help. This setting does not translate chats, model output or backend logs. Some diagnostic messages remain in Russian.

![English Client workspace](docs/client-en.png)

| Server overview | Model management |
|---|---|
| [![English Server](docs/server-en.png)](docs/server-en.png) | [![English model catalog](docs/models-en.png)](docs/models-en.png) |

<details><summary>Connected deployment · Russian interface</summary>

The Client shows a connected compute host alongside the chat workspace. The Server tracks GPU memory, component health and queued jobs. Host names and chat titles are hidden.

![Client welcome screen and workspace navigation](docs/client.png)

![Server overview with live resource usage and queue status](docs/server.png)

</details>

<details><summary>Model management · before connecting a backend</summary>

![Models panel](docs/models.png)

</details>

## How a task moves through the platform

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    participant A as Agent
    participant B as Model backend
    C->>S: Submit task via compute profile
    S->>A: Dispatch queued work
    A->>B: Request inference
    B-->>A: Output
    A-->>S: Progress, results and artifacts
    S-->>C: Update workspace
```

[Architecture](docs/ARCHITECTURE.md) · [Releases](https://github.com/RKTMedia/rkt-ai-platform/releases) · [Commit history](https://github.com/RKTMedia/rkt-ai-platform/commits/main/)

## Features

- Desktop and headless clients with local workspaces, chats, attachments, and persistent task state.
- A server control API and operator UI for model endpoints, queue visibility, and compute status.
- An installable Agent runtime with scoped tools, local execution, and optional model/media backends.
- Support for OpenAI-compatible endpoints and Ollama; ComfyUI integrations are optional and require your own installation and workflows.
- Project-scoped MCP, hooks, LSP, and skills configuration.
- No model weights, user conversations, credentials, or deployment data are included in this repository.

## Components

| Path | Purpose |
| --- | --- |
| `Client/` | Windows desktop UI and headless client |
| `Server/` | Local control API, operator UI, and service management |
| `Server/Agent/` | Compute-side runtime and tool implementations |
| `Shared/` | Shared Qt UI components |
| `docs/` | Public architecture and setup guides |

## Requirements

- Windows 10/11 for the included installers and desktop interfaces.
- Python 3.10 or later. Use a standard Python installation with `venv` support.
- A model endpoint you control, such as Ollama or another OpenAI-compatible server.
- Optional: ComfyUI and compatible workflows for image/video tasks.

The repository does not ship model files. Configure endpoints, model names, and local paths for your own environment before starting the Agent.

## Quick start

1. Clone this repository and install Python 3.10+.
2. Copy `Server/Agent/config/local.example.json` to `Server/Agent/config/local.json` and set your model URL and installed model name.
3. In PowerShell, install and start the Server:

   ```powershell
   Set-Location .\Server
   .\Install.ps1 -NoLaunch -NoShortcut
   .\Start-Control.ps1
   ```

4. Install and start the Client:

   ```powershell
   Set-Location ..\Client
   .\Install.ps1 -NoLaunch
   .\Start-Client.cmd
   ```

5. Add your compute endpoint in the Client settings. Keep API keys in environment variables or an OS-protected credential store, never in the repository.

More detail: [Operations](docs/OPERATIONS.md), [Client](Client/README.md), [Server](Server/README.md), and [Agent](Server/Agent/README.md).

## Optional PDF support and dependency licenses

PDF extraction and preview are optional. Install `Client/requirements-pdf.txt` or `Server/requirements-pdf.txt` only if you need those features. PyMuPDF is distributed under AGPL-3.0 or a separate Artifex commercial license; see [third-party notices](THIRD_PARTY_NOTICES.md). The MIT license in this repository covers RKTMedia-authored code and does not replace third-party license terms.

## About the maintainer

I publish [technical articles](https://rktsocial.com/blog) and [online tools](https://rktsocial.com/tools) in Russian. For custom development, integrations or help maintaining an existing project, [contact me through RKTSocial](https://rktsocial.com/). Please use GitHub Issues for public bugs and feature requests.

## Security

The Server listens on loopback by default. Do not expose its API directly to an untrusted network. If remote access is required, configure a trusted TLS endpoint, authentication, and network controls appropriate to your environment. Do not commit `config/local.json`, credentials, generated databases, model files, logs, or user workspaces.

## License

Original RKTMedia code is licensed under the MIT License. Third-party dependencies retain their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
