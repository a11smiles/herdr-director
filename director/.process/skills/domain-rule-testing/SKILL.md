---
name: domain-rule-testing
description: Test domain invariants using the project's admitted fixture, stream and actor-specific test commands.
---

Turn each changed invariant into an observable failure before changing the implementation. Where the criterion involves persistent mutations, exercise retries, concurrent callers and partial failure against isolated state. Use the project's source replacement or mutation check when required. Record the failing revision, passing revision, command and result. A QA analyst reuses the developer's valid heavy-run evidence and runs only the independent checks admitted for QA.
