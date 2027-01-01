# Server

The Server provides the local control API, queue coordination, compute status, and operator UI. It communicates with an installed Agent and does not include model weights.

## Install

Configure the Agent before installation, then run in PowerShell:

```powershell
Set-Location .\Server
.\Install.ps1 -NoLaunch -NoShortcut
.\Start-Control.ps1
```

`Install.ps1` creates a virtual environment and installs the declared Server dependencies. It copies the Agent into the selected Agent root if no compatible installation is present, and initializes a local device token. Keep the token and runtime data in their protected local locations.

## Network

The default listener is loopback. For remote Client access, configure a trusted TLS reverse proxy and explicit access policy. Do not expose the control API, Ollama, ComfyUI, or other model runtime ports directly to an untrusted network. See [API notes](docs/API.md) and [Operations](../docs/OPERATIONS.md).

PDF extraction is optional; install `requirements-pdf.txt` only when needed and review [third-party notices](../THIRD_PARTY_NOTICES.md).
