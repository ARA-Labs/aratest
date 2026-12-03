# dissclaimer

Experiment agents and continuous testing for
[aratest](https://github.com/ARA-Labs/aratest), the property tester for
[Agent-Native Research Artifacts](https://github.com/ARA-Labs/Agent-Native-Research-Artifact).
This plugin adds:

- **`openhands`**, an experiment agent in the `aratest.agents` entry-point
  group. It runs an `aratest` experiment request in a fresh OpenHands Docker
  container, where a language model writes and runs its own code. Host code
  then checks the model's draft report and publishes the final report.
- **`aratest continuous`**, a command that keeps an agent producing new cases
  for an ARA's claims and saves every violation as a record that plain
  `aratest replay` can recheck.
- **An agent skill, `aratest`**, that tells a coding agent how to use these
  commands.

## Install

```bash
pip install \
  "git+https://github.com/ARA-Labs/aratest.git@v0.1.3" \
  "git+https://github.com/ARA-Labs/aratest.git@v0.1.3#subdirectory=plugins/dissclaimer"
```

The agent needs Python 3.12, Docker, an OpenHands agent-server image pinned
by digest, and a model and API key in the environment (`LLM_MODEL`,
`LLM_API_KEY`, and optionally `LLM_BASE_URL`).

## The API key is exposed to the model's code

OpenHands copies the provider API key into the container where model-written
code runs, and that code has network access. Use only a dedicated key with a
spending cap that the provider enforces, and rotate it after any suspected
exposure. The agent refuses to start without a `credential_safety` section in
its configuration that records this. The budget limits in this package decide
when runs start and stop; they are not hard spending caps.

## Usage

Write the agent configuration (`runtime`, `output_limits`, and
`credential_safety`; see the docs) to `agent.yaml`, then:

```bash
aratest continuous start path/to/ara --agent openhands --agent-config agent.yaml \
  --run-usd 2 --budget-usd 20
aratest continuous status path/to/ara     # budget, runs, bindings, findings
aratest continuous stop path/to/ara       # let running experiments finish, then stop
aratest continuous findings path/to/ara   # findings and their replay commands
```

`start` runs in the foreground; run it under `tmux` or a service manager.
Each finding is a standard `aratest` record:
`aratest replay <record>` rechecks it without this package.

## Documentation

- [The dissclaimer plugin](https://github.com/ARA-Labs/aratest/blob/main/docs/dissclaimer/index.md):
  configuration reference, what a run does and writes, budgets, and the skill.
- [Continuous testing](https://github.com/ARA-Labs/aratest/blob/main/docs/dissclaimer/continuous.md):
  campaigns, budgets, scheduling, findings, and exit codes.

Licensed under MIT.
