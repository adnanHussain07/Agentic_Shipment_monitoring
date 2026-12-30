# Credentials: who holds what, and how to rotate it

Curriculum 3.5, secrets. Nothing here is in code or in git. "Vault" stands for a real secrets manager: our own issuer
([`app/mcp_server/auth.py`](../app/mcp_server/auth.py)) plays its part, behind the `CredentialProvider` interface in
[`app/security/credentials.py`](../app/security/credentials.py).

| Credential | Lives | Good for |
|---|---|---|
| Action token | 60 seconds, one use | One message, for one run and one shipment |
| Access token of a client or a specialist | 10 minutes | Reading, clients can also hand in events |
| Client secrets, `clients.json` | Until rotated | Asking for tokens. The executor's can't do anything else |
| Signing key, `signing_key.pem` | Until rotated | Signing tokens, only the issuer needs it |
| API token of a person | 90 days, or until replaced | Reading and starting runs. Deciding only with `--approver`. The API stores only its hash, the page keeps it in memory until sign-out |
| `ANTHROPIC_API_KEY`, `LANGFUSE_SECRET_KEY`, `POSTGRES_PASSWORD` | Until rotated | In `.env`, which is not in git |

## How a message goes out

1. The executor asks for a token for this run, this shipment and `notify_customer`. Over HTTP it logs in at the issuer, over
   stdio the same process signs it.
2. The token goes to the server in the `Authorization` header, or over stdio in the environment of a process that is started for
   this one message.
3. The server checks that the token is for exactly this message and marks it as used in the database.
4. The server reads the saved run itself: it must have recommended this message for this shipment, a person must have approved it if
   the rules ask for that, and the text must be our own template.

Without step 4, whoever could get a token could send a message nobody approved.

## Rotation

- **Tokens** need nothing, they expire.
- **Client secrets and signing key:** stop the server, delete both files in `data/mcp_auth`, start it again. It makes new ones, and
  every older token and secret stops working at once.
- **API keys:** make a new one with the provider, change `.env`, restart, then revoke the old one.
- **API token:** `python -m app.api.users add` with the same name replaces it, `remove` takes it away.
- **Database password:** see the [runbook](../infra/RUNBOOK.md). `scripts/setup_env.py` makes a random one, the old default is refused.

Only the account that runs the server can open the folder and the files. If a file was open to others, the server refuses it and says so,
because it may have been read or swapped.

## What someone with access to this machine could still do

- **With the developer's own Windows account, everything.** They can read the key and `.env`, sign tokens and write to the database. No
  control in this repository stops that.
- **With the database password, record an approval** or put a message into the outbox. It is in `.env` and in the settings of the containers, so
  whoever may use Docker on this machine can read it.
- **Approve under any name with the CLI.** `app.cli resume --by <name>` doesn't check who is typing. The API does, the name comes from the token.
- **As administrator, take over the folder.** Windows lets an administrator take any file.
