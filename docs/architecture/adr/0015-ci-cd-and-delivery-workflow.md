# ADR-0015: CI/CD and delivery workflow

- **Status:** Accepted (2026-12-06), decided by the owner during Phase 1 planning
- **Implementation:** Phase 1, slice 2 (CI and local hooks first), slice 4 (CD images, release automation). Cloud deployment stays in Phase 8 (needs cost approval).
- **Related:** [ADR-0001](0001-monorepo-pnpm-uv.md) (monorepo), [ADR-0005](0005-json-schema-contracts-and-codegen.md) (contract drift check), [ADR-0011](0011-security-model.md) (supply chain, secrets), [Phase 1 plan](../../roadmap/phase-1-plan.md)

## Problem

The project is built continuously, in small slices, by one developer working with an AI assistant. Every change must be proven to work before it reaches `main`, and `main` must always be deliverable. "Run the tests locally and trust it" doesn't scale. It is also easy for an assistant or a human to claim something passes when it doesn't.

## Decision

1. **Public GitHub repository, trunk-based development.**
   - `main` is always releasable.
   - Work happens on short-lived branches named after the feature (`feat/robot-registry`, `fix/...`), one slice or story per pull request. Branch names and PR titles carry the feature name, not the backlog ID (owner decision, 2026-12-07; earlier branches such as `feat/p1-04-contracts-codegen` predate it).
   - PRs are **squash-merged**. The PR title follows Conventional Commits (`feat:`, `fix:`, `docs:`, `ci:`, `chore:`), so the history drives versioning.
   - The **owner reviews and merges** every PR. The assistant commits, pushes and opens PRs only with explicit approval, and never merges.
   - No commit or PR carries AI attribution.
2. **`main` protected by a repository ruleset:**
   - a PR is required, and no direct pushes;
   - the required status check is the single aggregate job `ci-ok`;
   - the branch must be up to date before merging;
   - history must be linear;
   - force pushes and deletion are blocked.
3. **Local quality gates (fast feedback before CI):**
   - `lefthook` git hooks. **pre-commit:** formatter and linter on staged files only (Prettier and ESLint for TS; ruff format and ruff check for Python). **pre-push:** type-check plus unit tests.
   - The root script `pnpm verify` runs the same commands as CI.
   - Hooks speed things up, but CI is the gate, since hooks can be skipped.
4. **CI (`ci.yml`, on every PR and every push to `main`).** Jobs are filtered by path, and `ci-ok` aggregates them, treating skipped jobs as passed:
   - `pr-title`: Conventional Commits check.
   - `ts`: frozen install, ESLint (with module boundaries), `tsc --noEmit`, Jest unit and contract tests with coverage.
   - `python`: `uv lock --check`, `uv sync --frozen`, ruff, mypy strict, pytest unit and contract tests with coverage.
   - `contracts-drift`: regenerate TS and Pydantic code from the schemas, then `git diff --exit-code`.
   - `integration`: Testcontainers suites (Postgres, Redis, Kafka) on `ubuntu-latest`.
   - `stack-smoke`:
     - build the Docker images;
     - run `docker compose --profile infra --profile app up`;
     - wait for every healthcheck;
     - run a smoke script: login, register the robots, check that `GET /robots/live` changes between two calls;
     - tear down.
   - `security`: `dependency-review` on PRs, `pnpm audit --audit-level high`, and `pip-audit` on the exported uv lock. **CodeQL** (JS/TS, Python, Actions) runs in its own workflow.
5. **CD (`cd.yml`, on push to `main` after a merge):**
   - Rebuild the images for backend, telemetry-worker and simulator.
   - Scan them for critical vulnerabilities (fail on critical).
   - Push them to **GHCR** tagged `sha-<short>` and `main`, with build provenance attestations.
   - **release-please** keeps a release PR open from Conventional Commits. Merging it creates a semver tag and a GitHub Release with a changelog, and CD retags the images with that version.
   - Deploying to a hosted environment is out of scope until Phase 8.
6. **Supply chain:**
   - Third-party actions are pinned by commit SHA, with Dependabot updating them.
   - Each workflow gets least-privilege `permissions` (`contents: read` by default; `packages: write` only in CD).
   - Dependabot runs weekly with grouped updates for npm, uv, github-actions and docker.
   - GitHub secret scanning with push protection is on. Secrets never enter the repo; CI uses only ephemeral test credentials.

## Alternatives considered

| Alternative | Why not (now) |
|---|---|
| Private repository on GitHub Free | No branch protection or rulesets on private repos in the Free plan, so a red PR could be merged. Public also serves the portfolio goal. |
| Git-flow (`develop` + release branches) | Too heavy for one developer; slices are small and `main` is kept releasable |
| `husky` + `lint-staged` + `pre-commit` (Python) | Three tools for two languages. `lefthook` is one binary configured in one file |
| Deploy to a cloud environment on every merge | Costs money and needs infrastructure that doesn't exist yet (Phase 8) |
| Self-hosted runner on the laptop | Shares the 16 GB laptop with development; GitHub-hosted runners are free for public repos |

## Consequences

- **Pros:**
  - Every change on `main` has passed lint, types, unit, contract, integration and a full-stack smoke test.
  - Releases and changelogs are automatic.
  - The images are reproducible artifacts that are ready for Phase 8.
  - The workflow itself is a portfolio piece.
- **Cons:**
  - The PR loop adds a few minutes per change.
  - `stack-smoke` and `integration` are the slowest jobs, roughly 5 to 10 minutes (an estimate, to be measured).
  - The git author email becomes public, so a GitHub noreply address is used.
- **Risks:**
  - **Flaky integration tests erode trust.** A flaky test is fixed or quarantined with an issue, never retried silently.
  - **Dependabot's uv support has known lockfile issues**, hence `uv lock --check` in CI.
  - **Action versions must be verified** against their official repositories when the workflows are written.
- **Honesty note:** CI reduces regressions; it doesn't prove the absence of bugs. Quality still depends on the tests written for each change.

## Acceptance criteria

- A PR whose tests fail can't be merged: the ruleset blocks it, and this is shown once with a deliberately failing PR.
- `pnpm verify` locally and `ci-ok` in CI run the same checks.
- Merging to `main` publishes the three images to GHCR, and a release PR exists.
- No workflow has write permissions it doesn't need. Every third-party action is SHA-pinned.
