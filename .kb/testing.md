# Preface

This document outlines the testing strategy for the Hardware API monorepo. Testing is split into server-specific and client-specific concerns, with each sub-project documenting its own testing procedures.

Read the top-level `.kb/agents.md` file before continuing below.

# Overview

The Hardware API project defines tests at three levels:

- **Unit tests** – per sub-project, run via `just test` in each directory.
- **Integration tests** – Docker-based end-to-end tests validating client-server communication with sanitized certified-machine data.
- **Static analysis** – GitHub workflow analysis with `zizmor` (also run as a prek hook).
- **Hooks** – Git hooks are managed with `prek` (`.pre-commit-config.yaml` per project), including conventional commit message checks.
- **CI** – a single unified workflow in `.github/workflows/ci.yaml`.

# Important

Always use `just` commands, not the underlying tool invocations. Run linting and formatting before submitting code.

- `just test` – runs all unit tests (client, server, charm).
- `just install-hooks` – install prek git hooks (pre-commit and commit-msg).
- `just pre-commit [args]` (alias `just prek`) – run prek hooks.
- `just lint` – runs the prek `lint` hook group on all files (client, server, charm).
- `just format` – runs the prek `format` hook group on all files (client, server, charm).
- `just zizmor` – static analysis on GitHub workflows.
- `just integration` – Docker-based integration tests.

If any tests or commands are missing a `just` recipe, add it to the `justfile`.

Server- and client-specific details are in their respective `.kb/testing.md` files.
