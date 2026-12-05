---
name: test-environment
description: Run the assigned check through the project's isolated test environment with its configured resource pool.
---

Read the project's test-environment contract for the selected mode, pool and admitted command. Invoke the environment wrapper with the command as separate arguments. Let the wrapper allocate ports, lease databases and release its resources. Preserve exit status and isolated run identity in the evidence. A failed startup or interrupted run needs verified cleanup before its pool is reassigned. Keep credentials and fixture metadata private.
