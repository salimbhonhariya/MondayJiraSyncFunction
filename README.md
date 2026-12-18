# monday.com ⇄ Jira sync (Azure Functions, Python)

A runnable Azure Function (Python v2 programming model) that keeps a **mocked monday.com board** and a **mocked Jira project** in sync in both directions. Each side is an in-memory list. Changes arrive as webhooks, travel through an internal publish/subscribe broker, and leave as signed outbound webhooks.

The project includes a browser-based test console, a pytest suite and a PowerShell script that deploys to GitHub and Azure.

```
monday.com webhook ─► POST /api/monday/webhook ─► monday store ─► [monday.workitem.changed]
                                                                    │
                                                    monday→Jira consumer ─► Jira store
                                                                    │
                                                            [sync.completed] ─► outbound webhook to Jira (HMAC-signed)

Jira webhook ─────► POST /api/jira/webhook ─────► Jira store ───► [jira.issue.changed]
                                                                    │
                                                    Jira→monday consumer ─► monday store
                                                                    │
                                                            [sync.completed] ─► outbound webhook to monday.com (HMAC-signed)
```

## Project layout

```
function_app.py            HTTP routes (Azure Functions v2 model); no business logic
host.json                  Functions host settings
requirements.txt           Runtime dependencies (deployed)
requirements-dev.txt       Test dependencies (pytest)
local.settings.example.json  Template for local.settings.json (gitignored)
sync_app/
  config.py                Settings from environment variables / app settings
  models.py                MondayWorkItem, JiraIssue, allowed values, timestamps
  events.py                Event dataclasses and topic names
  broker.py                PubSubBroker: topics, subscriptions, event-ID dedup
  stores.py                In-memory monday.com list, Jira list, logs, sample data
  mappers.py               Field mapping in both directions, outbound payload shapes
  echo_guard.py            Recognises our own writes coming back (loop prevention)
  consumers.py             monday→Jira and Jira→monday sync handlers
  dispatcher.py            Outbound webhooks, HMAC-SHA256 signing and verification
  webhook_parsing.py       Inbound payload parsing and validation
  handlers.py              Request handling, independent of the Functions SDK
  service.py               Wires the pieces together (one container per process)
  test_ui.py               The test console page
tests/
  conftest.py              Fixtures and a fake outbound transport
  test_sync_flow.py        Unit and integration tests
scripts/
  deploy.ps1               GitHub + Azure deployment
```

## Endpoints

| Method | Route | Purpose |
|---|---|---|
| POST | `/api/monday/webhook` | monday.com webhook, including the `{"challenge": "..."}` handshake |
| POST | `/api/jira/webhook` | Jira webhook |
| GET | `/api/test-ui` | Test console |
| GET | `/api/sync/state` | Both lists, recent events, syncs and outbound webhooks |
| POST | `/api/sync/reset` | Reload the sample data |

In Azure, every endpoint needs a function key, sent as `?code=<key>` or the `x-functions-key` header. Keys aren't checked locally. Set `ENABLE_TEST_UI=false` to turn off the last three routes.

## How loops are prevented

A sync write to Jira makes real Jira send a webhook back. Without protection, that would sync back to monday.com, which would send another webhook, and so on. Four layers stop this:

1. **Sync writes never publish change events.** Only inbound webhooks publish `*.changed` events.
2. **Sync metadata.** Outbound webhooks carry `sync_metadata.origin = "sync:monday->jira"` (or the reverse) and an `X-Sync-Origin` header. An inbound webhook with that marker is ignored.
3. **Fingerprints of our own writes.** Real systems drop our metadata, so for five minutes after a sync write the app remembers a hash of the synced fields. An inbound webhook that would leave the record exactly like that is ignored as an echo. A genuine change clears the entry.
4. **Event-ID deduplication.** The broker remembers event IDs: monday.com `triggerUuid`, Jira `X-Atlassian-Webhook-Identifier`, or a hash of the body. A repeat is answered with `duplicate` and not processed again.

Conflicts use last-write-wins on `updated_at`. If the target record is newer than the source, the sync is skipped.

## Outbound webhooks

- Sent to `JIRA_CALLBACK_URL` (after a monday.com→Jira sync) or `MONDAY_CALLBACK_URL` (after a Jira→monday.com sync).
- When a URL isn't set, the webhook is still built, signed and shown in the test console, but not sent.
- The body is signed with HMAC-SHA256 using `WEBHOOK_SIGNING_SECRET`, in the header `X-Signature-SHA256: sha256=<hex>`. Receivers verify it over the raw body bytes, as `dispatcher.verify_signature()` does.
- Other headers: `X-Event-Id`, `X-Correlation-Id` and `X-Sync-Origin`.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `WEBHOOK_SIGNING_SECRET` | random per process | HMAC key for outbound webhooks. Set it in Azure; `deploy.ps1` does this for you. |
| `JIRA_CALLBACK_URL` | not set | Where monday.com→Jira outbound webhooks go |
| `MONDAY_CALLBACK_URL` | not set | Where Jira→monday.com outbound webhooks go |
| `ENABLE_TEST_UI` | `true` | Serve the test console, state and reset routes |
| `ECHO_TTL_SECONDS` | `300` | How long a sync write is remembered for echo detection |
| `JIRA_PROJECT_KEY` | `SYNC` | Project key for newly created Jira issues |

## Run locally

You need Python 3.10 or newer (3.13 recommended) and Azure Functions Core Tools v4.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
Copy-Item local.settings.example.json local.settings.json   # if it doesn't exist yet

python -m pytest          # run the tests
func start                # start the app
```

Then open http://localhost:7071/api/test-ui.

### Try it in the test console

1. Pick monday.com item **1001**, change its status to **Done**, then select **Save & fire monday.com webhook**. Jira issue **SYNC-101** becomes **Done**, and a signed outbound webhook to Jira appears.
2. Select **Echo last outbound webhook (metadata stripped)**. This plays Jira sending that change back to us. It's ignored as `echo_of_sync_write`, and nothing else fires.
3. Change Jira issue **SYNC-102** to **In Progress**. monday.com item **1002** becomes **Working on it**.
4. Edit item **1003** or issue **SYNC-103**, which aren't linked yet. A linked record is created on the other side.
5. Try **Re-send last webhook** (duplicate), **challenge handshake**, **malformed JSON** and **missing item ID**.

### Sample webhook requests

```powershell
# monday.com challenge handshake
Invoke-RestMethod -Method Post http://localhost:7071/api/monday/webhook -ContentType application/json `
  -Body '{"challenge":"abc123"}'

# monday.com: item 1001 status changed (real monday.com payload shape)
Invoke-RestMethod -Method Post http://localhost:7071/api/monday/webhook -ContentType application/json -Body @'
{"event":{"pulseId":1001,"boardId":5001,"columnId":"status","value":{"label":{"text":"Done"}},"triggerUuid":"demo-1"}}
'@

# Jira: SYNC-102 moved to In Progress
Invoke-RestMethod -Method Post http://localhost:7071/api/jira/webhook -ContentType application/json `
  -Headers @{ 'X-Atlassian-Webhook-Identifier' = 'demo-2' } -Body @'
{"webhookEvent":"jira:issue_updated","issue":{"key":"SYNC-102","fields":{"status":{"name":"In Progress"}}}}
'@
```

Status values are `Not Started`, `Working on it`, `Stuck` and `Done` in monday.com, and `To Do`, `In Progress`, `Blocked` and `Done` in Jira. Priorities are `Critical`, `High`, `Medium` and `Low` in monday.com, and `Highest`, `High`, `Medium` and `Low` in Jira.

## Deploy

`scripts/deploy.ps1` needs PowerShell 7.2+, git, the GitHub CLI (`gh`), the Azure CLI (`az`), Python and Core Tools (`func`), with `gh auth login` and `az login` already done.

```powershell
./scripts/deploy.ps1 -AppName monday-jira-sync-48213
```

The script:

1. Checks that the tools are installed.
2. Runs the tests.
3. Commits to Git on `main`, refusing to commit `local.settings.json` or publish profiles.
4. Creates or reuses the GitHub repository and pushes. It's private unless you pass `-Visibility public`.
5. Creates the resource group, storage account and Flex Consumption function app if they're missing.
6. Sets the signing secret, generating one if needed, and any callback URLs you pass.
7. Publishes the code and checks that the deployed webhook answers a challenge.

You can re-run it safely. Useful options include `-JiraCallbackUrl`, `-MondayCallbackUrl`, `-DisableTestUi`, `-SkipGitHub`, `-SkipAzure` and `-SkipTests`. Run `Get-Help ./scripts/deploy.ps1 -Full` for all of them.

**In-memory state in Azure:** each instance keeps its own lists, and they reset when the app restarts or scales. That's fine for a demo, but use real storage (below) for anything more.

## Moving to production

Each piece was built so it can be swapped on its own:

| Today | Replace with | Where |
|---|---|---|
| `InMemoryMondayStore` | monday.com GraphQL API: `items` query, `change_multiple_column_values` / `create_item` mutations | `stores.py` |
| `InMemoryJiraStore` | Jira Cloud REST API: `GET/PUT /rest/api/3/issue/{key}`, `POST /issue`, `/transitions` for status | `stores.py` |
| `PubSubBroker` | Azure Service Bus topics with one subscription per consumer, or Queue Storage. Set `message_id = event_id` and turn on duplicate detection. | `broker.py`, `function_app.py` |
| Consumers called by the broker | `@app.service_bus_topic_trigger` functions calling the same consumer methods | `function_app.py` |
| Single-attempt outbound send | Queue-triggered sender with retries and a dead-letter queue | `dispatcher.py` |
| `EchoGuard` dictionary | Azure Cache for Redis keys with an expiry, shared by all instances | `echo_guard.py` |
| Name-based assignee matching | User directory lookup (monday.com user ID ⇄ Jira accountId) | `mappers.py` |
| Inbound webhooks trusted after the function key | Verify monday.com's JWT `Authorization` header and Jira's webhook secret signature | `handlers.py` |
| `WEBHOOK_SIGNING_SECRET` app setting | Key Vault reference in the app setting | Azure configuration |
-------------------------------------------------------------------------------------------------------------------------------------------------------------------------
 How to see test ui:

 Run this command at terminal: and you will see test ui open at https://monday-jira-sync-19141.azurewebsites.net/api/test-ui?code=KjHyjnn3SJxTJ4GONYOLc9-mjnFKPYxRn2jfwnwqZ7TQAzFuGfnFcg==
 here is command:
 $key = az functionapp keys list -n monday-jira-sync-19141 -g monday-jira-sync-rg --query functionKeys.default -o tsv
Start-Process "https://monday-jira-sync-19141.azurewebsites.net/api/test-ui?code=$key"
--------------------------------------------------------------------------------------------------------------------------------------------------------------------------
<img width="1910" height="842" alt="1" src="https://github.com/user-attachments/assets/820e9ddf-dcd7-4d54-9946-2515ce9a6ef6" />
<img width="1910" height="842" alt="2" src="https://github.com/user-attachments/assets/dcb8a8ff-f506-451e-9c0a-e9e72ab350cb" />

