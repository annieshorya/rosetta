# ADR 005: The agent uses governed functions only

**Status:** accepted (Phase 3). Phase 6 added two functions over call notes, `get_call_notes` and
`search_call_notes`, under the same rules ([ADR 008](008-every-door-uses-the-viewers-own-access.md)).

## Context

An agent that writes its own SQL can read any table its user can, put personal data in a prompt, and
define "at risk" differently each time it is asked. Its answers are also hard to test.

## Decision

* The agent's only tools are four Unity Catalog SQL functions in the `ai` schema. They read gold tables
  only and return no name, email, phone number, date of birth or address. Tests check the SQL for both.
* The allow-list is in code (`TOOL_NAMES`). The spec's sketch loaded every function in the schema, which
  would turn any function added later into a tool.
* Churn risk is a gold table (`gold.customer_risk`), not logic in a function or a prompt, so a dashboard
  and the agent give the same answer.
* The graph is written out in LangGraph (model, tools, guard) rather than taken from a prebuilt agent,
  because the guard must run on every final answer. It also stops after 6 rounds of tool calls.
* Usage comes back per 7-day period, not per day as the spec had it. A model is poor at adding up 60
  daily rows, and quiet weeks are returned as zeros so that a drop to nothing is visible.
* Function parameters never share a name with a gold column. Inside a SQL function the column wins, so
  `WHERE customer_key = customer_key` would match every customer.
* Scores from code and scores from an LLM judge are reported separately. By default the judge is the
  same model as the agent, so the code checks (right numbers, right tools, no contact details) count for more.

## Consequences

* A question the functions do not cover gets "I cannot answer that". The evaluation set tests this.
* The functions limit what the agent is given, not what its user may do. On Free Edition the job runs as
  the workspace owner. In a shared workspace, run it as a service principal that has `EXECUTE` on these
  four functions and no `SELECT` on silver or bronze.
* Tests run the gold SQL and the functions in DuckDB, translated by sqlglot. That checks the logic, not
  that Databricks accepts the syntax; the `create_tools` task does that by calling each function.
