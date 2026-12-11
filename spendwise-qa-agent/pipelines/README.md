# Pipelines

The live CI/CD integration is in the repository root, where GitHub Actions reads it:

- `.github/workflows/spendwise-ai-qa.yml`: runs the QA agent on push, pull request, merge to main, nightly and manual dispatch (read-only token).
- `.github/workflows/spendwise-ai-qa-report.yml`: publishes the JUnit check run and the PR comment (trusted `workflow_run`).

Both call `agent/cicd/adapter.mjs` and `agent/cicd/pr-comment.mjs`. See `docs/cicd.md`.

The earlier draft (`github-actions.yml`) was replaced by these workflows.
