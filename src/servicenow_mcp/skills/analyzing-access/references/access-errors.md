# Access denials and incomplete answers

How to read what ServiceNow sends back when an identity can't see something. The 403, 401 and 404 messages below are quoted exactly, because they are what you match on. The first two 403s, the first 401 and the 404 were observed on a Brazil instance through the Table and Aggregate APIs; the "API level" 403 is as documented.

## Denials

| Status | `message` / `detail` | What happened | What to say and do |
|--------|------------------------|---------------|--------------------|
| 403 | `User Not Authorized` / `User is unauthorized to access table: <table>` | A table-level read ACL refused the identity. Every field on the table is denied. | Not assessable with this identity. Name the table and the role usually needed. Don't retry with other filters. |
| 403 | `Insufficient rights to query records` / `Field(s) present in the query do not have permission to be read` | The query filters on fields the identity can't read, and the instance rejects such queries (the field-ACL check on inbound queries is on). | Drop the condition on the hidden field, or filter on a readable one. If the field matters, it needs a role that can read it. |
| 403 | `User Not Authorized` / `Failed API level ACL Validation` | An ACL on the REST API itself (not the table) refused the call. Seen on scripted and product APIs. | Not assessable through that API with this identity. |
| 401 | `User is not authenticated` / `Required to provide Auth information` | Under API-key auth: no REST API access policy maps the key's authentication profile to this API. Table reads can work while the Aggregate API or single-record GET is refused. | Not a bad key. Use `list_records` instead, or ask an admin to add an access policy for that API. |
| 401 | anything else | Wrong or expired credentials, or basic auth refused for this user. | Run `mcp-server-servicenow --check`; it names the cause. |
| 404 | `No Record found` / `Record doesn't exist or ACL restricts the record retrieval` | `get_record` or `get_ci` on a record that doesn't exist, or that a read ACL hides from this identity: the two answer the same. | Don't say the record doesn't exist. Look for it with `list_records` (`sys_id=<sys_id>`): 0 rows there are just as ambiguous, so say it is missing or not readable with this identity. |

## Silent effects (no error at all)

| Symptom | Likely cause | How to check |
|---------|--------------|--------------|
| 0 rows, but the data should exist | Row-level read ACLs or security data filters hide every row. | `aggregate_records` may still count the rows. Count above zero with no rows listed means the rows are hidden. |
| Fewer rows than `limit`, yet more exist | The limit is applied before ACLs remove rows. | Keep paging with `offset`. |
| A requested field is missing from every row | A field-level ACL hides it, or the field doesn't exist. `list_records` adds a `warning` naming it. | Check the field on the table's schema, if the identity can read it. |
| A dot-walked field (`role.name`, `group.name`) is empty, or left out, on some rows | The referenced record is hidden from this identity, and a filter on the same dot-walk can still match. No warning appears unless every row leaves the key out. Observed: `role.name` empty or absent on `admin` grants. | Request the reference itself (`role`) too: its sys_id still comes back. Report the value as not readable, not as empty. |
| A filter changes nothing: the "filtered" count equals the unfiltered count | A condition on a field the table doesn't have, on a hidden field, or with an operator the instance doesn't recognise is ignored rather than rejected. Observed: `caused_byISEMPTY` and `caused_byISNOTEMPTY` returned the same 67 incidents on an instance whose incident table has no `caused_by` field. | Run the query without the condition and compare. `list_records` checks the fields in `query=` too: if one is missing or hidden, the warning appears (a dot-walk only when you pass `fields=`). A missing field is not an access problem: check the name with `get_table_schema`. |
| Counts are available but rows are not | The Aggregate API counted rows that the Table API won't return to this identity (observed: a count of 67 incidents next to 0 readable rows). | Report the count, and say the rows are not readable with this identity. The property `glide.rest.service.stats.row.level.acl.enabled` makes the Aggregate API check the table read ACL on the fields it groups by. It is on by default on new instances and off on upgraded ones. Observed with it on: an identity that could read no incidents got a 403 on a grouped count, while the same count without `group_by` still returned 67; an identity that could read them got both. So a plain total can include rows this identity can't read, whatever the property says. |

## Sources
- [Enforce field ACLs for inbound query requests](https://www.servicenow.com/docs/r/brazil/platform-security/instance-security-hardening-settings/sc-enforce-field-acls-for-inbound-query-requests.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/platform-security/instance-security-hardening-settings/sc-enforce-field-acls-for-inbound-query-requests.md)
- [Configure API key - Token-based authentication](https://www.servicenow.com/docs/r/brazil/platform-security/authentication/configure-api-key.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/platform-security/authentication/configure-api-key.md)
- [Create REST API access policy](https://www.servicenow.com/docs/r/brazil/platform-security/authentication/create-api-access-policy.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/platform-security/authentication/create-api-access-policy.md)
- [Table API](https://www.servicenow.com/docs/r/brazil/api-reference/rest-apis/c_TableAPI.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/api-reference/rest-apis/c_TableAPI.md)
- [Aggregate API](https://www.servicenow.com/docs/r/brazil/api-reference/rest-apis/c_AggregateAPI.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/api-reference/rest-apis/c_AggregateAPI.md)
- [Available system properties](https://www.servicenow.com/docs/r/brazil/platform-administration/r_AvailableSystemProperties.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/platform-administration/r_AvailableSystemProperties.md)
- [Security data filters](https://www.servicenow.com/docs/r/brazil/platform-security/security-data-filters.html) · [source](https://github.com/ServiceNow/ServiceNowDocs/blob/cdde164fcb10/markdown/platform-security/security-data-filters.md)
