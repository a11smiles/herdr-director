---
name: database-migrations
description: "Design and review safe multipli T-SQL schema scripts in ddl/, constraints and transactional data changes."
---

# Database migrations

Owner: SQL developer.

1. Identify the affected aggregates, ownership, access patterns and current schema.
   Schema changes are hand-written T-SQL scripts in `ddl/`; Dapper doesn't generate migrations. Find out how
   they are deployed and in what order.
2. Design explicit keys, foreign keys, uniqueness, nullability and check
   constraints. Keep group membership, license assignments and access sources separate.
3. Check what happens when allocation, redemption and refunds run concurrently.
   Choose transaction boundaries and isolation levels with the business developer
   and document the tradeoffs.
4. Prefer additive expand/contract changes when compatibility matters. Keep schema
   changes separate from backfills, and estimate locks and data volume.
5. Write rollback or forward-recovery steps. Stop before anything that loses data
   unless it's approved with a recovery plan.
6. Test on an isolated database, starting from both a clean schema and representative
   earlier states. Check constraints, failed transactions, rerunning the migration,
   backfill correctness and the relevant query plans.

Output: the migration's purpose, compatibility and recovery notes, which invariants
it covers, and evidence from actually running it.
