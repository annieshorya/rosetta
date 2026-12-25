# ADR 007: Tags drive the masks, and a new column is hidden until it is approved

**Status:** accepted (Phase 5)

## Context

Phase 2 tags every personal column in Unity Catalog, but a tag alone hides nothing. Sources also change: when
billing adds a field, Auto Loader adds a bronze column, silver ignores it, and nobody is told that a new column
of email addresses is readable.

## Decision

* **Policies on tags, not masks on columns.** One attribute-based policy per PII category is attached to the
  catalog and applies to every column whose `pii_category` tag matches. The other option, a `MASK` clause on each
  column, would have meant listing every column of every table in the pipeline SQL and repeating a decision that
  `mappings.yaml` already holds. Approving a mapping is now the same act as deciding its mask.
* **Who, and what they see, are in two places only.** `semantic/access.yaml` names the groups.
  `src/governance/functions.sql` holds the masked form of each category.
* **Masks keep a little that is useful:** the email provider, the last three digits of a phone number and the year
  of birth. Names and addresses are hidden completely.
* **Unreviewed means hidden.** A column with no approved mapping gets the category `unreviewed`, and its mask
  returns NULL. `load_data` tags columns right after the pipeline refresh.
* **The identity that refreshes the pipeline is exempt from every policy.** A refresh reads through the policies,
  so a masked identity would write masked values into silver and gold for good.
* **Drift ends in the Phase 2 approval flow.** The check compares column names with `mappings.yaml`, the LLM
  proposes a mapping from the column's shapes, and a pull request asks a person. GitHub Actions runs it daily,
  because a Free Edition workspace cannot reach GitHub.
* **An incomplete answer is asked for once more.** Llama 3.3 sometimes breaks the JSON and leaves fields out, and a
  mapping without a description fails the checks. The pull request says when this happened. The full Phase 2 run
  does not ask again, because its scores should show the model as it is.
* **The branch name is a hash of the new columns,** so the same columns are proposed once, not every day.

## Consequences

* Policies need governed tags, so `pii_category` and `row_scope` are now account-level tags with fixed values. A new
  category must be added in the code before a column can be tagged with it. Deleting one of these tags while the
  policies exist makes every query on the catalog fail.
* A column is unmasked from the end of the pipeline refresh until the tagging task finishes, about a minute.
  Reading bronze needs a grant, and nobody but the owner has one.
* Group changes take a few minutes to take effect in policies.
* The row filter works on tables that have a state column. Phase 5 left `gold.customer_risk`, `gold.invoice_history`
  and `gold.usage_daily` without one, so they were not filtered. Phase 6 added it
  ([ADR 008](008-every-door-uses-the-viewers-own-access.md)).
* Files in the landing volume are not masked. Access to them is controlled by grants on the volume.
* A person who can only see masked values cannot join tables on phone number or email.
* Merging a drift pull request classifies the column. Using it in silver is a separate change to the pipeline.
