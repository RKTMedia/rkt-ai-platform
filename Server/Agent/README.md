# Agent

Agent is the compute-side runtime for model backends, queued tasks, artifacts, and registered tools. It runs with the permissions of its local operating-system account; prompts and project documentation do not grant additional access.

## Configure

Copy `config/local.example.json` to `config/local.json` in the Agent installation directory. Set `backend.url`, `backend.model`, and any required environment variable referenced by `backend.key_env`. Keep `config/local.json`, API keys, runtime state, and user data out of source control.

Configure `RKT_AGENT_PYTHON` or pass `-Python` to `Install.ps1` if more than one Python installation is present. Use a standard Python installation with `venv` support.

## Optional integrations

The Agent can use an operator-installed ComfyUI service and optional workflows. Model files, speech engines, and workflows are provided by the operator and are not downloaded by this repository. Professional tools are installed separately using the corresponding optional requirements file.

The WebUI and Expert bridge are optional. The Expert bridge starts only when its HTTPS base URL and node ID are configured; it also requires a locally provisioned client credential.
