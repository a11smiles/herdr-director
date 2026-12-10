# Hourly train build

The scheduled build verifies candidates through the [delivery exemption procedure](../../skills/record-exemption/SKILL.md#verify-at-train-time).

Read the project's train configuration and the [merge train workflow](../../workflows/merge-train.md). The owning broker admits the scheduled train-build slot, records its candidates and binds its checks to the train head. Use the assigned build operation. Resume the existing slot after an interrupted response. Run the [provenance check](provenance-check.md) against the resulting train PR.
