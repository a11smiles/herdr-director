---
paths:
  - "ddl/**/*.sql"
---

- Write T-SQL for Azure SQL Database.
- Enforce approved uniqueness and integrity requirements at the database boundary,
  not only in application code. Take business semantics from the owning GitHub issue.
- Keep independently changing associations and lifecycle state separate; agree
  the schema with the business developer against the approved requirements.
- Store money as `bigint` integer micro-units, 6 decimals (110.6383862993 is stored as 110638386), with a `char(3)` currency column beside it; banker's rounding, once, at the edge.
- Scripts are additive (expand, then contract) with rollback or forward-recovery notes. Destructive scripts need an approved recovery plan.
- Views and procedures list columns explicitly; never `SELECT *`.
- Name SQL test cases (and the node data tests in `data/tests/`) `{ObjectOrProcedureUnderTest}_{WhatIsBeingTested}_{ExpectedResultOrAction}`, the same convention as C#:
  - Always all three parts, never two. The first part matches the object under test exactly.
  - A unit test covers exactly one object or procedure; a test that exercises several is an integration test. Split such unit tests and fix their fixtures.
  - No tracking tags (issue, task or designer references) in names.

## Binding rules: zero-failure gate and object naming

- **R1 Zero failure.** One command, `pnpm test:sql`, run from a fresh container,
  deploys every migration V1.0.0→latest, runs `flyway validate`, then every SQL
  suite and the node data tests. It must exit 0 on the first run: no reruns, no
  order dependence, no exceptions.
- **R2 No versioned or phase-labelled object names**, for any object type: no
  `V\d+` or `_v\d+` suffix and no `P\d\d` plan prefix. Change objects in place
  (`CREATE OR ALTER` / `ALTER`); never add a parallel version of an object.
- **R3 Naming convention.** Use PascalCase domain names with no table prefix.
  Name entity tables in the plural; name lookup, state and mass-noun tables in
  the singular. Constraint and index names use the table name exactly as
  written. Names are always explicit; never rely on system-generated names.

| Object | Pattern | Example |
| --- | --- | --- |
| table | `dbo.{Name}` | `dbo.Contacts`, `dbo.OrderStatus` |
| view | `vw_{Name}` | `vw_Geography` |
| procedure | `usp_{Name}` (never `sp_`) | `usp_CompleteAccount` |
| function | `fn_{Name}` | `fn_NormalizeEmail` |
| table type | `tt_{Name}` | `tt_OperationKey` |
| trigger | `tr_{Table}_{Event}` | `tr_Contacts_Update` |
| primary key | `PK_{Table}` | `PK_Contacts` |
| foreign key | `FK_{Table}_{RefTable}` | `FK_StateRegions_Countries` |
| unique constraint or index | `UQ_{Table}_{Cols}` | `UQ_StateRegions_CountryId_Name` |
| non-unique index | `IX_{Table}_{KeyCols}` (INCLUDE columns excluded) | `IX_Transactions_UserId_XtnDate` |
| check | `CK_{Table}_{Rule}` | `CK_Contacts_Subject` |
| default | `DF_{Table}_{Column}` | `DF_LessonNoteRequests_CompletedAt` |

- Join multi-column keys with `_`. If one table has two foreign keys to the
  same referenced table, add the referencing column:
  `FK_{Table}_{Column}_{RefTable}`. Procedure, function, table-type and
  trigger rows cover future objects; the DDL has none yet.
- New objects follow R3, each with an explicit name. Existing objects keep
  their names, even where they differ from R3 or are system-generated; nothing
  is renamed (product owner, Q-NAMING).
- Apart from those existing objects, the only exemption is
  `dbo.flyway_schema_history` and its constraints. Flyway
  owns and names that table, and `data/flyway.conf` pins it.
- Enforcement: `data/tests/naming-convention.test.mjs` scans migrations
  statically. `data/tests/integration/naming-convention.sql` checks every user
  object, index and constraint in the catalog after a fresh deploy, including
  `is_system_named = 0`, except for a fixed baseline list of the existing
  objects. Both run in `pnpm test:sql`.
