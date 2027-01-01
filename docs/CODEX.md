# Codex in maintenance / Codex в сопровождении

The maintainer used Codex from initial implementation through release engineering. Codex is an external development tool, not a required runtime or a service started by the installer. GitHub Actions executes deterministic tests and builds without an OpenAI key.

Разработчик использовал Codex с начала разработки до выпуска установщиков. Codex работает как внешний инструмент сопровождения. Установщик не запускает его, а сборка GitHub Actions не требует ключа OpenAI.

## Three roles / Три роли

```mermaid
flowchart LR
 C[Codex] -->|CLI / API| S[Server]
 S --> A[Agent + configured LLM]
 A -->|Results| S
 S -.->|Evidence and draft| V[Optional Supervisor]
 V -.->|Review| S
 S -->|Job status| C
```

1. **Orchestration.** Codex can inspect repository changes, submit a scoped job, follow its status and verify outputs against tests. The operator supplies access to the relevant host and tools.
2. **Execution.** Agent uses the selected backend and tools under the existing permission policy. The backend can change independently of the orchestrator.
3. **Review.** The optional [Supervisor](../Server/rkt_control/supervisor.py) can use a separate model to inspect evidence, arithmetic and consistency. It returns a recommendation, not a second tool execution. A passing review does not prove a successful install or model run.

Это вариант интеграции, а не обязательная цепочка каждого запроса. Codex ставит задачу и проверяет результат, Agent работает с выбранной моделью, а Supervisor может независимо оценить доказательства. Разрешения ОС, ограничения инструментов и обязательные подтверждения сохраняются.

## Operator examples / Примеры управления

From the installed Server folder with the control service running / Из каталога Server при работающей службе:

```powershell
.\scripts\Invoke-RktControl.ps1 -ControlRoot $PWD.Path -Action status
.\scripts\Invoke-RktControl.ps1 -ControlRoot $PWD.Path -Action models
```

The [control script](../Server/scripts/Invoke-RktControl.ps1) reads local credentials and supports submit, job, pause, resume and cancel. See the [API contract](../Server/docs/API.md). Keep job payloads, logs and API credentials out of issues.

From Client / Из каталога Client:

```powershell
.\.venv\Scripts\python.exe -m rkt_client.headless --list-approvals
.\.venv\Scripts\python.exe -m rkt_client.local_api status
```

The first command works without a GUI. The second requires the running desktop Client: its current-user IPC API is read-only (status, chats, events). Unattended work is possible for authorized operations, not for every desktop action.

Первая команда работает без GUI. Вторая требует запущенного Client: локальный IPC доступен только на чтение. Для автономной работы используются headless-команды и API Server. Скрипт управления читает локальные учётные данные. Не публикуйте содержимое заданий, журналы и ключи.
