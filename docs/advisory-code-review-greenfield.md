# Set up advisory code review in a new repository

Start with a small PR that can be checked using synthetic data and an offline test. This example uses Python, a repository named `example-project`, and `main` as both the default branch and PR target. The shared review workflow also supports other languages and PR targets. Use the [onboarding guide](advisory-code-review.md) for the full configuration reference.

## 1. Choose the first review scope

Initialize the repository's default branch and confirm that GitHub Actions is enabled. The verification workflow belongs in the consuming repository.

- Identify the default branch, the first PR target, and the paths the reviewer may receive. If contributors open PRs against `dev`, make `dev` the first target in both workflows and put the review caller on the default branch.
- Choose one deterministic check that covers the pilot path. For the sample below, commit a Python module at `src/example.py` and a real test for it at `tests/test_example.py`. Add `tests/__init__.py` so that `python -m unittest tests.test_example -v` can import the test module. Replace the module, test, and paths with those for your project.
- Commit repository-specific review standards to the default branch's root `AGENTS.md`. Document which material changes require human verification. The shared reviewer combines those rules with the pinned [Codon review baseline](../.github/verification/review/baseline-v1.md).
- For a repository with manual or deploy-only CI, use a separate PR workflow for the first pilot. Keep verification read-only and use commit-bound evidence from its own run. Review [credential isolation](advisory-code-review.md#check-credential-isolation) before granting OpenAI OIDC in a repository that also deploys to a cloud provider.

## 2. Create the PR verification workflow

Save this example as `.github/workflows/project-verification.yml`. The example installs Python, checks the PR's merge candidate, runs one unit test module, and emits one evidence artifact. Adapt the check command and evidence labels together.

```yaml
name: Project verification

on:
  pull_request:
    branches: [main]
    types: [opened, reopened, synchronize, ready_for_review, edited]
    paths:
      - 'src/example.py'
      - 'tests/test_example.py'
      - 'tests/__init__.py'

permissions:
  contents: read

jobs:
  unit:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - name: Check out the PR merge candidate
        uses: actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd # v6.0.2
        with:
          ref: ${{ github.sha }}
          fetch-depth: 2
          persist-credentials: false

      - name: Verify the revision and pilot scope
        run: |
          test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
          if ! git diff --quiet HEAD^1 HEAD -- . \
            ':(exclude)src/example.py' \
            ':(exclude)tests/test_example.py' \
            ':(exclude)tests/__init__.py'; then
            echo "::error::Changes outside the pilot scope require human review."
            exit 1
          fi

      - name: Set up Python
        uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
        with:
          python-version: '3.11'

      - name: Run unit tests
        run: python -m unittest tests.test_example -v

      - name: Write verification evidence
        run: |
          ANALYZED_SHA="$(git rev-parse HEAD)" python -I - <<'PY'
          import json
          import os
          from pathlib import Path

          env = os.environ
          evidence = {
              "repository": env["GITHUB_REPOSITORY"],
              "component": "example-project",
              "check": "unit",
              "trigger_sha": env["GITHUB_SHA"],
              "analyzed_sha": env["ANALYZED_SHA"],
              "run_id": int(env["GITHUB_RUN_ID"]),
              "run_attempt": int(env["GITHUB_RUN_ATTEMPT"]),
              "state": "passed",
          }
          (Path(env["RUNNER_TEMP"]) / "verification-evidence.json").write_text(
              json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
          )
          PY

      - name: Upload verification evidence
        uses: actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f # v6.0.0
        with:
          name: verification-example-project-${{ github.sha }}-${{ github.run_id }}-${{ github.run_attempt }}-unit
          path: ${{ runner.temp }}/verification-evidence.json
          if-no-files-found: error
          retention-days: 90
```

The event's `paths` filter starts verification if any listed path changes. The diff check catches mixed-scope changes and fails verification, which routes those PRs to a human. PRs that touch only other paths stay outside this pilot. If you add another check, upload a separate artifact from its successful job and list its check ID in the caller.

## 3. Connect the review caller

Copy the [caller example](advisory-code-review.md#2-add-a-caller-on-the-default-branch) into `.github/workflows/codex-review.yml`. Use a full, reviewed shared-workflow commit SHA. The [shared workflow revision used to validate this example](https://github.com/Codon-Ops/.github/blob/4d8810e06adb68cea468d86eefcdeb9d6a494c5e/.github/workflows/codex-review-reusable.yml) includes GitHub App and Jira publishing. The GitHub App and Jira snippets in the guide extend the same `with` and `secrets` maps.

| Caller field | Value for this example |
| --- | --- |
| `on.workflow_run.workflows` | `[Project verification]` |
| `verification_workflow` | `project-verification.yml` |
| `verification_component` | `example-project` |
| `required_checks` | `unit` |
| `target_branches` | `main` |
| `source_paths` | The approved default-branch file paths, one per line. Here, use `/src/example.py` and `/tests/test_example.py`. |

The verification workflow and the caller use different references. Verification tests GitHub's candidate merge commit. The caller uses the repository's default branch for its workflow and supporting files. Its reviewer receives the current PR title, description, and diff, as well as the question and relevant conversation for follow-ups. See [how to scope review inputs](advisory-code-review.md#scope-what-codex-receives).

## 4. Configure access and run the smoke test

1. Set up a dedicated OpenAI API project and restricted service-account mapping. Configure the repository Actions variables and keep `CODEX_REVIEW_ENABLED=false` while preparing the setup. [OpenAI configuration](advisory-code-review.md#3-configure-openai-workload-identity-and-github-variables)
2. To use the organization bot, verify its repository installation and Actions credentials. Add Jira only if the project has an approved Jira issue scope. [GitHub App setup](advisory-code-review.md#4-configure-the-comment-author-and-command) · [Jira setup](advisory-code-review.md#5-opt-in-to-jira-comments)
3. Merge the two workflows to the default branch. If the PR target differs, land the verification workflow on that branch as well and verify the target's test command. Set `CODEX_REVIEW_ENABLED=true` and open a small, same-repository PR that is ready for review. [Hosted smoke test](advisory-code-review.md#6-run-a-hosted-smoke-test)
4. Confirm the initial decision, push a second commit and verify the same comment updates, then ask `/code-review` about that revision. Exercise a human handoff in a separate synthetic case. If Jira is enabled, compare the Jira comment ID, body, and update timestamp before and after the push and again after the slash-command reply. Keep the pilot advisory while checking its results.
