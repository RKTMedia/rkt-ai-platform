# Architecture

RKT AI Platform is split into installable Client, Server, and Agent components. The same source repository contains these components so shared contracts and UI primitives can evolve together; deployments may install them on separate computers.

## Components and data flow

1. **Client** owns local workspaces, chats, user settings, and the desktop/headless experience. It connects to a configured compute endpoint and can run selected tools locally under the configured permission mode.
2. **Server** exposes the local control API, coordinates jobs and queue state, and provides an operator interface. It is a control-plane client of the Agent, not a separate inference engine.
3. **Agent** runs on the compute host, owns backend integrations and scoped execution tools, and reports task state and artifacts through the Server API.
4. **Shared** contains reusable Qt widgets used by the desktop and operator interfaces.

The Client can use independent compute profiles. Chat state is scoped to its workspace and owner; a compute selection does not grant filesystem or network access on another host. Tool registration and operating-system permissions remain separate from prompts and documentation.

## Optional integrations

- Model backends are selected through local configuration. Model weights are provided and managed by the operator.
- ComfyUI workflows, speech engines, MCP servers, LSP processes, hooks, and other tools are optional integrations.
- PDF parsing uses an optional PyMuPDF dependency. Other document formats use their declared Python packages.
- The optional Expert bridge is disabled unless `RKT_EXPERT_API_BASE_URL` and `RKT_EXPERT_NODE_ID` are configured.

## Network and trust boundaries

The Server defaults to loopback. Remote use requires an operator-managed TLS endpoint and explicit network/authentication policy. Credentials, user workspaces, model files, generated artifacts, and runtime databases belong outside the source tree. See [Operations](OPERATIONS.md) for deployment guidance.
