---
name: provenance-check
description: Collect exact-head provenance evidence for an individual pull request or train review.
---

Identify the assigned PR and revision. Run the registered provenance checker with `--pr <number>` and retain its output and exit code. Run the optional locator only when the project enables its endpoint and supplies the command. Record `NOT-RUN` and the observed reason when an optional locator is unavailable. Verify that the receipt identifies the reviewed head. Follow the train provenance workflow for a train PR and the reviewer role for an individual PR.
