---
name: record-exemption
description: Record or verify an owner-approved delivery exemption at the reviewed revision.
---

# Delivery exemption

## Verify at train time

The broker invokes the project's configured verifier. Completed Work Review uses `verify-train <pr>` at the reviewed head. Train assembly and promotion use `verify-train <prs> --apply --train <train> --report <file>` with the selected PR numbers. Read the retained result for the assigned operation.

The bundled verifier recognizes `exempt (approved <ref>): <problem>` and `EXEMPT <problem> (approved <ref>)`. It checks the comment author's configured owner account, the exact approved problem, the quoted ruling and its recorded time. The train uses the verified include list. A read error stops the operation.

Use the project's existing exemption procedure and owning role. Record the person's actual authorization, the exact failing delivery-check line, the PR and its head. Verify it at completion review, train assembly and promotion as required. An exemption cannot mask a build or test failure. Retain the evidence link and respect the check's exit code. Expired or mismatched authority does not permit delivery.
