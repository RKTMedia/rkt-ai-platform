# Server API

The Server exposes its control API on the configured listener. The default listener is loopback; the port and authentication options are in `config.json` and `config.example.json`.

The machine-readable API schema is available in [`openapi.json`](openapi.json). Authenticate only through the supported local device/session flow. Do not publish device tokens, prompts, attachment contents, or response bodies when reporting an issue.

For remote access, place the Server behind a trusted TLS endpoint and enforce an explicit access policy. Do not expose the API or model runtime directly to the public Internet.
