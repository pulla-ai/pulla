# Architecture

The Vue application talks to a Starlette server over authenticated HTTP and session event streams. The Resultflow engine is independent of model vendors. A versioned declaration defines the intent, route, file slots, optional steps, read capabilities and actions that need confirmation. The same service validates transitions from the human workbench and agent tools.

| Layer | Responsibility |
| --- | --- |
| Resultflow & templates | Validate files, persist revisions, clear downstream facts on revision, prepare and reconcile external actions, index eligible archives. |
| Accounts and skills | Enforce access on the server, resolve group assignments, manage personal capabilities and published versions. |
| Harness | Resolve the current provider/model, run Claude Agent SDK, stream turn events, mediate tools and permissions, resume sessions. |
| Container and browser | Bind one account's workspaces into its runner. Run CLI, browser, desktop input and file operations within that account. |
| Storage | Local SQLite uses WAL. PostgreSQL deployments share a connection pool and a versioned schema. Resultflow relations are scoped by template kind, including distinct trial namespaces. A database row authorizes file retrieval. PostgreSQL stores the digest and size of delivery files, with original bytes in the data volume. |

Connector packages add integrations without changing the conversation loop. Template versions remain bound to Resultflows already started. Rehearsals and live runs use separate namespaces. Health checks distinguish the live HTTP process from database and sandbox readiness.

## Reproduce the long-run check

Set `PULLA_MODEL`, `PULLA_BASE_URL` and `PULLA_API_KEY` for a Messages-compatible model, then run `uv run --no-sync python scripts/check-long-order.py`. It makes 50 sequential provider requests using synthetic source statements. The harness HTTP client requests one Markdown receipt per step. The benchmark checks the source ID and balance before handing the original to a temporary SQLite Resultflow. The final result includes the model ID, request count, accepted originals and wall time. A separate regression exercises the same number of delivery steps on both database backends without a model call.

## Personal agents

The stateless Streamable HTTP endpoint at `/mcp` authenticates account-bound tokens and calls the same Resultflow, archive, template and skill services as the web app. Four bundled MCP Apps display records and previews. User-authorized cards and version checks protect confirmation. [Client setup and Permissions](MCP_SERVER.md)
