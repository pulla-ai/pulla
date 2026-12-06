# Reporting a vulnerability

Use the repository’s **Security → Report a vulnerability** form when enabled. Otherwise contact a maintainer through the repository owner's published private contact channel. Include the affected version, deployment type, impact and a minimal description using synthetic data. Share sensitive details only in private. Maintainers will confirm receipt, coordinate a fix and agree on disclosure timing.

The Docker socket gives the trusted server control over the Docker host. Run it on a dedicated machine or VM. Account sandboxes receive account-specific mounts. The sandbox has network access and the agent requests permission to access files outside the active session. Treat host administrators, container images and model providers as trust boundaries. Keep credentials and database backups protected. See [Container security](docs/CONTAINER_AND_SECURITY.md).
