---
name: database-migrations
description: Plan and verify schema migrations against the project's current and supported earlier database states.
---

Read the deployment order and the query and transaction contracts that use the changed schema. Specify keys, uniqueness, nullability and transaction boundaries for the written invariant. Separate backfill from structural changes where their compatibility or lock requirements differ. Exercise a clean database, a supported earlier state, an interrupted migration and a retry in isolated fixtures. Record the actual resulting data, compatibility window and recovery procedure. Data loss requires the applicable owner decision.
