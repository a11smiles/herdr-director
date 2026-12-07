# Test the shared process

Run these commands from the repository root. The runner copies the shipped `.process` tree into a temporary installation and creates a disposable home for the test commands.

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
