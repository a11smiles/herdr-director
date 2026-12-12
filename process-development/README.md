# Test the shared process

Run these commands from the repository root. The runner copies the shipped `.process` tree into a temporary installation and creates a disposable home for the test commands.

Pull requests and pushes to `main` run the Director tests, unit suite, four partitions of the retained suite, and Docker integration suite in parallel on GitHub-hosted Linux runners. Each job has a 55-minute budget including setup. Pushing a newer revision cancels the superseded run on the same pull request. A timeout fails its job. GitHub reports queue time separately from execution. Provider qualification uses existing authenticated harnesses on the release machine. The hosted tests require only read access to the repository.

    python3 process-development/run-tests.py --suite unit

During development, select a test by its module, class and method. Repeat
`--case` to run several cases from the same unit, integration or provider suite.

    python3 process-development/run-tests.py --suite unit --case test_dispatch.DispatchTests.test_five_per_stage
    python3 process-development/run-tests.py --suite retained

The integration suite exercises independent project registration, broker recovery, stage limits, signing, worker isolation, and train assembly. It uses Git, OpenSSH, Node.js, Python 3, the Herdr Core `hc` command, and a local Docker engine. Build the two disposable images on the machine that will run the suite.

    docker build -f process-development/tests/fixtures/harness.Dockerfile -t process-vetting-harnesses:disposable process-development/tests/fixtures
    docker build -t process-vetting-native-director:disposable process-development/tests/native
    python3 process-development/run-tests.py --suite integration

Run these three groups together with `python3 process-development/run-tests.py --suite offline`.

The provider suite uses your existing Claude, Codex, and Copilot CLI logins to verify real model responses, signed Governor decisions, and steering a running worker through Herdr. It sends synthetic assignments to the selected providers and can consume provider usage. Run it with `python3 process-development/run-tests.py --suite provider`. Use `--suite all` to run every group.

The maintainer harness (release and qualification tooling, registers, and the project-adoption rehearsals against a sample adopting project) lives beside these tests; see `process-development/harness/README.md`. Its opt-in suite is `PROCESS_VETTING_MULTIPLI_CLONE=<checkout of the sample project> python3 process-development/run-tests.py --suite adoption`. It is not part of `offline` or `all` and never runs in CI.
