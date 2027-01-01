# Agent WebUI integration

The WebUI pipe uses the local Agent runtime directory. Set `RKT_AGENT_ROOT` when the Agent is installed outside the source directory. The WebUI and Agent must be able to reach each other through an operator-configured local transport.

Do not expose an unauthenticated WebUI or model endpoint to an untrusted network. Configure authentication, TLS, and network restrictions in the hosting service. The WebUI is optional and is disabled in the default configuration.
