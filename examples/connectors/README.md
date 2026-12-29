# Connector packages

Open **Enterprise → Connectors → Import** and select a `.connector.json` file. Review its destinations and capabilities before confirming. Use separate credentials for test and production. Every external write from a Resultflow requires a person to confirm its prepared request.

| Package | Inputs and destination |
| --- | --- |
| [GitHub Issues](github-issues.connector.json) | Read, create or comment on a repository issue. Set the token slot to a fine-grained token limited to the intended repository and Issues permissions. |
| [Feishu webhook](feishu-webhook.connector.json) | Send a group card. Store the final component of the bot webhook URL in the hook credential field. Intended for bots that accept this webhook configuration. |
| [Session login and query](session-auth-demo.connector.json) | Two read capabilities share a login function and its per-run cookie jar. Replace the example host and set the test credential before use. |
| [HTTP echo](httpbin-demo.connector.json) | Inspect a GET response or confirm a POST to httpbin.org. Enter public sample text. The service requires network access. |
