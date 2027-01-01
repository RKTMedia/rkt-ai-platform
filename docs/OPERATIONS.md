# Installation and operations

## Before installation

- Use a supported Windows 10/11 host and Python 3.10+ with `venv`.
- Select a model backend and install its model separately. Model weights and ComfyUI workflows are not part of this repository.
- Choose separate data locations for user workspaces, runtime state, generated media, and model files.
- Keep credentials in environment variables or an OS-protected store. Do not place secrets in `config.json`, source control, or support logs.

## Configure the Agent

Copy `Server/Agent/config/local.example.json` to `Server/Agent/config/local.json`. Set the backend URL and the exact installed model name. If the backend needs an API key, set the environment variable named by `backend.key_env` in the Agent's service account context. Configure optional media tools only after installing their backends and workflows.

## Install Server and Client

Run the included PowerShell installers from their component directories:

```powershell
Set-Location .\Server
.\Install.ps1 -NoLaunch -NoShortcut
.\Start-Control.ps1

Set-Location ..\Client
.\Install.ps1 -NoLaunch
.\Start-Client.cmd
```

Use the installer switches shown by `Get-Help .\Install.ps1` for optional professional tools, startup behavior, or media features. Run installers under the account that will own the local runtime, unless your service design requires a dedicated account.

## Configure compute and network access

Add the Server endpoint in Client settings and select the intended model/backend. The Server's default listener is loopback. For remote clients, put a trusted TLS reverse proxy or equivalent authenticated gateway in front of it and restrict access at the network layer. Do not expose model runtimes or unauthenticated control ports directly to the Internet.

## Runtime data and upgrades

Runtime state and user data are separate from source code. Preserve the configured data directories and user settings when upgrading. Review a release's component versions and notes before applying it. The first public release starts a public update baseline; it is not an automatic migration of private deployment state.

## Troubleshooting

- Confirm the configured Python interpreter supports `venv` and matches the component requirements.
- Confirm the model service is reachable from the Agent host and the configured model name exists.
- Check the local Server/Agent service logs without including tokens, prompts, attachments, or personal data in a public issue.
- For PDF features, install the optional PDF requirements and review their dependency licenses.
