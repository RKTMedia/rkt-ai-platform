# Changelog

## 3.6.24 public revision 4

- Select English, Russian or system language in the Windows Client and Server. Restart to apply.
- Localize Agent CLI help and interactive prompts. Preserve conversation content and model responses.
- Add English screenshots for the workspace, control center and model catalog.

## 3.6.24 public revision 3

- Build separate Client, Server and Agent online installers from tracked public files.
- Compile Python sources, run component tests and check installed imports on Windows.
- Restore the Server control script authorization scheme and support in-place Agent integration.
- Document Windows installation and the optional Codex orchestration workflow.

## 3.6.24 public revision 2

Restore the authentication module and Python identifiers omitted or changed by the publication filter. The welcome screen now handles an empty preset list. Component versions are unchanged.

### Selected source commits before publication

| Date | Source reference | Change |
| --- | --- | --- |
| 2026-12-27 | 1d7ccda | Qt workspace and control center, transactional upgrades |
| 2026-12-27 | e46e15c | Explicit file previews and bounded dialogs |
| 2026-12-28 | 6b24181 | Native galleries and live compute dashboard |
| 2026-12-28 | cd22c90 | Composer, navigation and media conversations |
| 2026-12-28 | 1d8e85a | Interrupted streams and thumbnail caching |
| 2026-12-28 | cede7df | Chart rendering and form improvements |
| 2026-12-29 | 67091e2 | Bounded generation and history access |
| 2026-12-29 | 0947fd4 | Per-compute model catalog and drafts |
| 2026-12-29 | 8d66f2c | Workspace indexing and large snapshots |
| 2026-12-29 | 6d975d1 | Media pipelines and scoped transfers |
| 2026-12-29 | 6bf248b | Inference and media progress |
| 2026-12-29 | 2f5737d | Optional startup TOTP and scoped device tokens |

References identify original source revisions, not GitHub commits.

## 3.6.24 — public source release (2027-01-01)

- Published the self-hosted Client, Server, Agent, and Shared components for independent installation.
- Preserved component versions: Client `3.6.66`, Server `3.6.57`, Agent `3.6.37`.
- Added bilingual setup and architecture documentation, generic configuration examples, and third-party license notices.
- Kept PDF support optional so the default dependency set does not install PyMuPDF.
- Removed private deployment details, local credentials, user data, and internal operational reports from the public tree and published history.

Earlier internal release notes are not included in the public repository.
