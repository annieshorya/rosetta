# ADR 008: Search, chat, Genie and the dashboard use the viewer's own access

**Status:** accepted (Phase 6)

## Context

Phase 5 masks personal data and filters rows for whoever runs a query. Phase 6 adds four new ways to reach the same
data: AI Search over call notes, a chat page, a Genie space and a dashboard. Each has a convenient default that would
skip those rules. An app runs as its own service account, a dashboard can embed its publisher's access, and AI Search
does not apply masks or row filters at all.

## Decision

* **Call notes are redacted before they leave silver.** The customer's own name, email, phone number, date of birth and
  address are replaced by `[name]`, `[email]` and so on. Gold, the search index and the agent only get the redacted
  text. The text as typed stays in bronze and silver under a mask.
* **The search index only ranks.** `search_call_notes` takes note ids from the index and reads the text from
  `gold.call_notes`, where the row filter applies. Nobody but the owner gets access to the index itself, because
  anyone who can read it can read the redacted notes of every state.
* **The app acts as the person using it.** It uses the token Databricks passes on with each request. If that token is
  missing it answers nothing, because falling back to the app's own account would show that account's data. The app's
  account is given no access to data, so there is nothing to fall back to.
* **The dashboard does not embed credentials,** and it never reads the `record` column of the quarantine, which holds
  rejected rows as delivered.
* **Genie does not know the personal columns.** Masks would protect them, but hiding them also stops Genie from
  writing queries that return nothing useful.
* **The state column is on every customer-level gold table.** In Phase 5 the row filter missed the tables without one.
* **The app calls the functions through the SQL Statement API** with values sent as parameters. The toolkit used by
  the evaluation runs as the job, not as a person.
* **Call notes are Databricks only.** AI Search has no counterpart in the Phase 4 targets, so the compiler skips them.

## Consequences

* **Note search works for the owner only.** AI Search checks the person asking, even inside a function that its owner
  may use. The plan was that the owner's access would be enough; the test account showed that it is not. Granting the
  index to others would skip the row filter, so it stays closed. The likely way out is an index that holds only note
  ids and vectors made in advance, which would be safe to grant. The other five functions work for everyone who may
  use them.
* Everyone who uses the app, Genie or the dashboard needs their own grants. That is more work than sharing one
  account, and it is the point.
* Redaction knows whose note it is and removes that person's details. Another person named in a note, such as a
  partner, is not found.
* The index returns the 100 closest notes and the row filter runs after that. A regional team can get fewer results
  than it asked for, or none, although more notes in its region would match.
* `gold.monthly_revenue` has no state because it holds company totals. A regional team that is granted it sees them.
* The Snowflake and BigQuery tables get the new state columns only when they are deployed again.
* Free Edition stops an app after 24 hours. `databricks bundle run churn_assistant` starts it again.
* The app installs a pinned list of packages. Without it pip searched for a matching set for more than four minutes.
  The first list installed but could not be loaded, and unit tests with a scripted model did not notice, so CI now
  installs it and loads the packages.
