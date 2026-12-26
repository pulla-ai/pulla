# Contributing

**Design principle:** Assume external returns and real-world inputs are chaotic. Preserve raw receipts and hand judgment to the agent — do not build brittle `if-else` trees trying to enumerate every possible response shape in code.

**Contribute a connector package.** Start with [the echo example](examples/connectors/httpbin-demo.connector.json). Declare inputs, exact destinations, credentials by name and output filenames. Import the package into a fresh instance, test the read and the write preview, then open a PR with the package and synthetic examples. See [Connector authoring](docs/CONNECTORS.md).

Use Python 3.11+, uv, Node 22 and a Docker Engine. Install with `uv sync --extra dev --extra server --extra harness --extra postgres` and `npm --prefix web ci`. Run `uv run --no-sync pytest`, `uv run --no-sync ruff check src tests`, `npm --prefix web test` and `npm --prefix web run build`. To exercise both databases, set `PULLA_TEST_DATABASE_URL` to a disposable PostgreSQL 16 database whose test role can create schemas.

Describe the user-visible change and how you verified it. Include a regression test for changes to permissions, work-order advancement, external writes or recovery. Contributions are distributed under the [Pulla Community License](LICENSE). Follow our [code of conduct](CODE_OF_CONDUCT.md). Report security issues privately via [SECURITY.md](SECURITY.md).
