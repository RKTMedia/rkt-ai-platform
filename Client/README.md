# Client

The Client provides the Windows desktop UI and headless entry point. It stores local workspace/chat state and connects to compute endpoints configured by the operator.

## Install

From PowerShell:

```powershell
Set-Location .\Client
.\Install.ps1 -NoLaunch
.\Start-Client.cmd
```

The installer creates a component-local virtual environment. For optional professional tools, use `-ProfessionalTools`. Configure a compute profile in Client settings before starting a chat; the public build intentionally contains no preconfigured RKT/external environment endpoints.

## Configuration and data

Use `professional.example.json` as a structure example, not as a ready-to-run profile. Replace its owner, project root, paths, and remote endpoints with values for your environment. Keep tokens in environment variables or an OS credential store. User workspaces and credentials should remain outside the repository.

PDF preview and extraction are optional: install `requirements-pdf.txt` and review [third-party notices](../THIRD_PARTY_NOTICES.md). PyMuPDF is not installed by the default GUI requirements.
