## QA matrix

| Row | Command | Head | Exit | Summary | Result |
| --- | --- | --- | --- | --- | --- |
| terraform-ci | `run` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | not recorded | passed 50/50 | PASS |
| infra-policy | `run` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | 0 | static check, no test counts | PASS |
| typecheck | `pnpm typecheck` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |
| test-conventions | `pnpm check:tests` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |
| backlog | `pnpm check:backlog` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |
| lint | `pnpm lint` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |
| unit-all | `pnpm test` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |
| process | `pnpm run test:process` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |
| build | `pnpm build` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED: hosted CI pending publication |

## Row timing

The QA report records no row start, end or duration, so row timings are unknown.

## External waits

None recorded in the QA report.

## Independent QA report

Pre-publication QA. Hosted CI, PR metadata and mergeability await publication.

Pre-publication QA. Hosted CI, PR metadata and mergeability await publication.

| Gate | Result | Evidence |
| --- | --- | --- |
| G1 | BLOCKED | Local git rev-parse verified aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa. PR head comparison pending publication. |
| G2 | PASS | Measured on the head. |
| G3 | PASS | Measured on the head. |
| G4 | PASS | Measured on the head. |
| G5 | PASS | Measured on the head. |
| G6 | PASS | Measured on the head. |
| G7 | PASS | Measured on the head. |
| G8 | PASS | Measured on the head. |
| G9 | PASS | Measured on the head. |
| G10 | PASS | Measured on the head. |
| G11 | PASS | Measured on the head. |
| G12 | PASS | Measured on the head. |
| G13 | BLOCKED | Full project matrix awaits hosted CI. |
| G14 | PASS | Measured on the head. |
| G15 | PASS | Measured on the head. |
| G16 | PASS | Measured on the head. |
| G17 | BLOCKED | Hosted delivery check pending publication. |
| G18 | BLOCKED | Hosted mergeability pending publication. |
| G19 | BLOCKED | Scanning and review threads pending publication. |
| G20 | BLOCKED | PR body and metadata pending publication. |
| G21 | PASS | Measured on the head. |
| G22 | PASS | Measured on the head. |
| G23 | PASS | Measured on the head. |
| G24 | PASS | Measured on the head. |
| G25 | PASS | Measured on the head. |
| G26 | PASS | Measured on the head. |
| G27 | BLOCKED | Delivery reviewer runs final pushed-head gates after publication. |
| G28 | PASS | Measured on the head. |
| G29 | PASS | Measured on the head. |
| G30 | PASS | Measured on the head. |
