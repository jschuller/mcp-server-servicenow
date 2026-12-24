# Testing against a live instance

The unit suite (`uv run pytest`) drives the server in memory with mocked HTTP. This page covers the checks that need a
real instance: which identities to test with, what each one should see, and how to read the results. Releases run
them as part of [RELEASING](../RELEASING.md) step 2.

Nothing is installed on the instance. Each identity is an integration user with roles and an API key or OAuth client,
and credentials come only from the environment, started under a secret-store launcher (never from a file or the
command line). In the examples, `<secret-launcher>` stands for any launcher that reads an item from your secret store and puts its value in the environment.

## Identity tiers

What a tool can do depends on the ServiceNow identity behind it, so one identity tests one tier. Use four:

| Tier | Roles | Auth | Tools listed, no flag | Expected refusals |
|---|---|---|---|---|
| Read-only, API key | `itil`, `snc_read_only` | API key, with a REST API access policy for Table API GET only | 14 | 401 on the Aggregate API (`aggregate_records`) and on single-record GET (`get_record`, `get_ci`), where the 401 names the `list_records` call that still works, and on the Service Catalog API (`get_catalog_item`), where it names the missing access policy. 403 on `get_table_schema` (needs `personalize_dictionary`) and on each `find_references` source |
| Read-only, client credentials | `snc_read_only` only | OAuth client credentials | **22** | 403 on `cmdb_ci` and the aggregates; 404 for records an ACL hides. It cannot read its own role rows, so hiding the write tools fails open (by design: ServiceNow still refuses every write) |
| Admin, read-only | `admin`, `snc_read_only` | OAuth client credentials | 14 | none for reads; every write refused |
| Admin, writer | `admin` | OAuth client credentials | 22 | none; the write smoke creates and deletes a scratch incident, an empty update set and two Service Catalog orders |

The counts are for 0.9.x: 14 read tools and 8 write tools (`tests/inventory.py`). `--read-only` lists 14 for every
tier.

## The smoke

`scripts/stdio_smoke.py` runs the real server over stdio with one identity. Pass the tier's tool count with
`--expect-tools`, so an unexpected fail-open is a FAIL instead of an INFO line:

```sh
# API key tier
<secret-launcher> SERVICENOW_API_KEY=<store item> -- env \
  SERVICENOW_INSTANCE_URL=https://<pdi>.service-now.com SERVICENOW_AUTH_TYPE=api_key \
  uv run python scripts/stdio_smoke.py --profile readonly --expect-tools 14

# A client-credentials tier: blank username and password, so a local .env can't turn it into the password grant
<secret-launcher> SERVICENOW_CLIENT_SECRET=<store item> -- env \
  SERVICENOW_INSTANCE_URL=https://<pdi>.service-now.com SERVICENOW_AUTH_TYPE=oauth \
  SERVICENOW_CLIENT_ID=<client id> SERVICENOW_USERNAME= SERVICENOW_PASSWORD= \
  uv run python scripts/stdio_smoke.py --profile readonly --expect-tools 22
```

Every run also starts the server with `--skills off --read-only` and checks the `skills off:` lines: 3 resources plus
the schema template, no `skill://`, the read tools, and instructions that name no skill.

`scripts/verify.py --live` runs this smoke with `--profile readonly`, together with `--check` and a size check of
`get_table_schema` on `change_request` against the instance, and ends with one `VERIFY:` line. It reads the same
environment variables, never a `.env` file, and replaces the instance and credential values in what it prints.

Use `--profile readonly` for the three read tiers and `--profile write --expect-tools 22` for the writer. The write
profile deletes what it creates, also after a failed step, and names an incident or an order that it could not remove
(`NOT deleted`, `NOT cleaned up`). Afterwards, check that no incident whose short description contains `stdio smoke
(safe to delete)` and no update set named `mcp smoke (safe to delete)` is left.

The write profile also places two real orders, "Apple iPhone 13" and "USB-C power adapter" from the platform's demo
catalog, so run it only on an instance where a real order harms nothing, and with the demo data installed (without the
two items the first `order` line is a FAIL). It checks what a mocked test can't: that ServiceNow stored the answers
and the defaults, that the order is for the other user, and that its flow waits for an approval. It then rejects each
request, which ends the flow, and deletes it. Deleting a request without rejecting it first leaves its flow waiting
for ever. For a request that is named as `NOT cleaned up`, set its approval to rejected in `sc_request`, then delete
it, and cancel a flow that still waits in `sys_flow_context`.

## What "0 rows" means

The same empty answer means three different things, and the server says which only where it has evidence:

| Cause | Example | What the server adds |
|---|---|---|
| **Hidden**: an ACL hides the rows | `sys_journal_field` for an identity without `admin` or `audit_viewer` | a `warning` that the entries are not assessable, not empty, and how to read the record's own journal fields |
| **Hidden**, any other table | `incident` for an identity without `itil` | for `list_records`: a `warning` with ServiceNow's own count and how many of this page's rows are hidden (`list_ci` has no such warning) |
| **Empty**: there are no such rows | `sys_audit` for a record created without auditing, read by an identity with `admin` or `audit_viewer` | nothing (without those roles: the hedged `warning`) |
| **Nonexistent**: the record or field isn't there | a dangling reference; a field the table doesn't have | for a field: a `warning` that the condition was ignored |

A record an ACL hides answers `get_record` with 404, the same as one that doesn't exist; the error says both.
`servicenow://instance` lists in `unavailable` each value the identity can't read (build and default time zone need
`admin`).
