# AI Agent Instructions for Clingwrap

This document provides guidance for AI agents working on the clingwrap codebase.

## Project Overview

Clingwrap is a debugging information collection tool that bundles system state
data into a zip file for later analysis. It is a relatively simple project with
a single main module.

## Where the documentation lives

| Question | Document |
|----------|----------|
| Where do I start reading? | [docs/index.md](docs/index.md) |
| How is it put together? | [ARCHITECTURE.md](ARCHITECTURE.md) |
| How do I install it, and what does it depend on? | [docs/installation.md](docs/installation.md) |
| How do I configure it? | [docs/configuration.md](docs/configuration.md) |
| What command types exist? | [docs/command-types.md](docs/command-types.md) |
| What does a real config look like? | [docs/examples.md](docs/examples.md) |
| How do changes merge, how are dependencies updated, and how are releases cut? | [docs/development.md](docs/development.md) |
| How is a pull request from a fork reviewed and merged? | [MERGE-TEMPLATE.md](MERGE-TEMPLATE.md) |
| Which files has a human actually read? | [REVIEWS.md](REVIEWS.md), and "Review tracking" in [docs/development.md](docs/development.md) |
| How do I report a security problem? | [SECURITY.md](SECURITY.md) |

New user-visible documentation belongs in `docs/`; this file and
`ARCHITECTURE.md` are a summary and an index into it.

[MERGE-TEMPLATE.md](MERGE-TEMPLATE.md) is the process for reviewing and
merging a pull request that came from a fork. Read it before approving
CI on one, not after: approving a fork's run is what lets a stranger's
code execute on the runners, and the process exists to put the reading
in front of that click. Enqueueing is a second such click, because
GitHub's approval setting does not cover merge queue runs.

## Key Files

| File | Purpose |
|------|---------|
| `clingwrap/main.py` | Core implementation - all job classes and CLI |
| `pyproject.toml` | Project metadata, dependencies, and build configuration |
| `clingwrap/examples/*.cwd` | Example configuration files |
| `clingwrap/tests/` | Unit tests, run by stestr via `.stestr.conf` |
| `docs/` | Documentation directory |

## Architecture

The codebase uses a job-based architecture:

1. **Job base class** - Common functionality for all job types
2. **FileJob** - Copies individual files to the ZIP archive
3. **DirectoryJob** - Recursively processes directories, yielding FileJobs
4. **ShellJob** - Executes shell commands with timeout
5. **ShellEmitterJob** - Runs scripts that generate additional job definitions

Jobs are processed depth-first to minimize memory usage.

## Code Style

- Python 3.9+ compatible
- Line length: 120 characters (flake8 configuration)
- Single quotes for strings except docstrings
- Use oslo.concurrency for process execution

## Testing

Run tests with:

```bash
tox -epy3
```

Run linting with:

```bash
tox -eflake8
```

A test must never execute a gathered configuration: doing so runs the
bundle's shell commands against the machine running the tests. Stop
`gather()` at configuration parsing instead; the one exception is
`EmittedJobTestCase`, which replaces the shell_emitter command. See "Running the tests" in
[docs/development.md](docs/development.md).

## Common Tasks

### Adding a New Command Type

1. Create a new class inheriting from `Job` in `clingwrap/main.py`
2. Implement `__init__` calling `super().__init__(**kwargs)`
3. Override `execute()` or `_execute_inner()` as appropriate
4. Add the class to `JOB_MAP` dictionary
5. Document the new type in `docs/command-types.md`

### Adding a New Built-in Example

1. Create a new `.cwd` file in `clingwrap/examples/`
2. Document it in `docs/examples.md`
3. Update `docs/index.md` to list the new example

## CI Infrastructure

The project uses GitHub Actions for CI:

- `functional-tests.yml` - Main CI: flake8 linting, unit tests, the source
  size ratchet, requirements validation, and automated Claude Code review,
  behind a `check_paths` filter job so a docs-only change does not pay for a
  virtual machine
- `pr-re-review.yml` - Re-trigger automated review via bot comment
- `pr-retest.yml` - Re-run functional tests via bot comment
- `supply-chain.yml` - Scans the git history for leaked credentials and
  the agent context with skillsaw, deliberately unfiltered and not a
  required check
- `mermaid-lint.yml` - Renders every mermaid diagram in the tracked
  markdown; path-filtered to markdown and so deliberately not a required
  check
- `release.yml` - Automated PyPI releases with Sigstore signing
- `export-repo-config.yml` - Daily repo configuration export
- `codeql-analysis.yml` - GitHub CodeQL security scanning
- `prune-reviews.yml` - Expires human review marks whose file has changed and
  imports shakenfist/development's reviews of the template copies here, then
  commits both back to `develop`

Dependency updates are the exception: Renovate runs this repository from
a fleet runner in shakenfist/development, not from a workflow here. Do
not add `renovate.yml` -- a second Renovate over one repository races
the runner -- and add nothing to the top level of `renovate.json`, since
a key set there replaces the fleet preset's value and silently stops the
policy applying. See "Dependency updates" in
[docs/development.md](docs/development.md).

Changes merge to `develop` through the merge queue, never around it: a
release tag is only accepted on a commit whose queue run passed. A new
`functional-tests.yml` job goes in the `needs:` of "Can enqueue" and "Can
merge". `mermaid-lint.yml` is the deliberate exception: it can fail a pull
request without being reachable from either. See
[docs/development.md](docs/development.md).

### Bot Commands

In PR comments, authorized users can use:

- `@shakenfist-bot please re-review` - Trigger another automated review
- `@shakenfist-bot please retest` - Re-run functional tests

### Generated files not to edit by hand

- `REVIEWS.md` and `.vscode/*.weaudit*` - human review marks, written by
  `tools/review-tracking.sh` and by `prune-reviews.yml`.
- `.github/exported-config/` - written by the daily `export-repo-config.yml`
  run from the live GitHub settings. Change a setting in GitHub and let the
  export follow.
- `.vscode/review-scope.toml` is the exception: it is hand-written policy
  deciding which files get reviewed at all, so a change to it needs the same
  review as a change to code, and `functional-tests.yml`'s path filter
  deliberately does not skip it. See "Review tracking" in
  [docs/development.md](docs/development.md).

### Pre-commit Hooks

Run `pre-commit run --all-files` before committing. Hooks include:

- `skillsaw` - Agent context linting (also run in CI)
- `actionlint` - GitHub Actions workflow linting
- `shellcheck` - Shell script linting
- `source-size-ratchet` - Fails when a source file over 1,500 lines grows past
  its entry plus 5% headroom in `tools/source-size-baseline`, or when a file's comment blocks
  over 15 lines grow past its entry in `tools/comment-block-baseline`, or when
  either crosses its threshold with no entry (also run in CI). The comment
  pass reads workflows, shell and other configuration that the length pass
  does not. Taking either past its ceiling (the comment pass has no headroom) means raising the entry by hand in the same change,
  and saying in the pull request description why it should grow rather than
  split. Never edit `tools/source-size-ratchet.py`: it is a byte-for-byte copy
  of a shakenfist/development template, changed there and re-synced. See
  "Source file size" and "Comment blocks" in
  [docs/development.md](docs/development.md).
