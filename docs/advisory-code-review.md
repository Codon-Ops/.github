# Enable advisory Codex review in a Codon repository

The [shared workflow](../.github/workflows/codex-review-reusable.yml) reviews a PR after its verification workflow completes. It posts one revision-bound `PASS` or `HUMAN_REVIEW_REQUIRED` comment and answers `/code-review` questions from humans with repository write access. A human decides whether to merge.

## 1. Connect the project's verification workflow

Use the project's existing lint, build and test tools. Run its verification on the `pull_request` event so the revision checked is the GitHub merge candidate. Keep the verification job names and artifacts stable. Publish one evidence artifact per required check, using this name format.

```text
verification-<component>-<merge-candidate-sha>-<run-id>-<run-attempt>-<check-id>
```

For example, a job checking the `web` component can name its artifact `verification-web-${{ github.sha }}-${{ github.run_id }}-${{ github.run_attempt }}-typecheck`. Upload a small report with the check ID, analyzed revision and result. Use the actual checkout revision and make sure it matches the event's merge candidate. The shared reviewer checks that the verification run succeeded and that every expected, unexpired artifact matches the current candidate and attempt. An incomplete run routes to a human. Evidence from project CI is advisory.

## 2. Add a caller on the default branch

Set the trigger to the **name** of your existing verification workflow. Set the input to that workflow's **filename**. Copy this example to `.github/workflows/codex-review.yml` and replace `REVIEWED_SHARED_COMMIT_SHA` with the full SHA of the reviewed commit in this repository that contains the shared workflow. Use approved default-branch source paths and list only the PR targets intended for review. Make the verification workflow's branch filters match.

```yaml
name: Codex advisory review

on:
  workflow_run:
    workflows: [Project verification]
    types: [completed]
  issue_comment:
    types: [created]

permissions: {}

concurrency:
  group: >-
    codex-review-${{ github.event.comment.id && format('reply-{0}', github.event.comment.id) ||
    github.event.workflow_run.pull_requests[0].number && format('pr-{0}', github.event.workflow_run.pull_requests[0].number) ||
    format('run-{0}', github.event.workflow_run.id) }}
  cancel-in-progress: false

jobs:
  review:
    permissions:
      actions: read
      contents: read
      id-token: write
      pull-requests: write
    uses: Codon-Ops/.github/.github/workflows/codex-review-reusable.yml@REVIEWED_SHARED_COMMIT_SHA
    with:
      verification_workflow: quality.yml
      verification_component: web
      required_checks: typecheck,unit
      target_branches: main,staging
      source_paths: |
        /web/src/
```

The calling job's permissions are the ceiling for the shared workflow. The model job gets GitHub read access and OIDC. A separate publisher job gets permission to write PR comments. The model's instructions use the shared baseline and constitution at the pinned release, plus the caller's root `AGENTS.md` from its default-branch revision when present. Keep private project instructions in the consuming repo. This shared repository is public.

GitHub needs the caller on the default branch to receive these events. Review starts for eligible same-repository, non-draft PRs after their verification finishes. The PR can target any branch listed by both workflows. A base-only update can require a fresh PR verification run. Follow-up questions use ordinary PR conversation comments.

## 3. Configure OpenAI workload identity and GitHub variables

Create or select an OpenAI API project for the consuming repository. Map the GitHub workload identity to a dedicated service account in that project, with restricted model-request permissions. You can reuse the organization's GitHub workload identity provider and create a separate service account mapping for each repo.

- **Issuer** will be `https://token.actions.githubusercontent.com`.
- **Audience** defaults to `https://api.openai.com` in this workflow.
- Match `repository` to the consuming repository, `ref` to its default branch, and `workflow_ref` to the caller file at that default branch. For example, `Codon-Ops/example-project/.github/workflows/codex-review.yml@refs/heads/main`.
- Write the provider and service account identifiers into repository Actions variables `OPENAI_IDENTITY_PROVIDER_ID` and `OPENAI_SERVICE_ACCOUNT_ID`. Set `OPENAI_WIF_AUDIENCE` if the provider uses a custom audience.
- Set `CODEX_REVIEW_MODEL` to a model enabled for the OpenAI API project. The workflow uses medium reasoning effort. Set `CODEX_REVIEW_ENABLED=true` when the pilot is ready.

The caller claims still identify the consuming repository and workflow path when the job is implemented in a reusable workflow. To restrict a new mapping to a particular shared release as well, match `job_workflow_ref` to the observed shared workflow claim. Coordinate any such condition with pin upgrades. Project-level cost attribution follows the OpenAI API project that owns the service account.

For exact steps, see [OpenAI workload identity for GitHub Actions](https://developers.openai.com/api/docs/guides/workload-identity-federation/github-actions) and [GitHub OIDC with reusable workflows](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-with-reusable-workflows).

## 4. Configure the comment author and command

By default, replies use the slash command `/code-review` followed by a space and a question. Set the
`follow_up_command` input to choose a different command, such as `/ask-review`. Use lowercase letters,
digits, and hyphens after the leading slash. An existing caller can set `/codex-review` explicitly
when it upgrades. The command is checked on new comments, and replies from earlier commands can
still provide context for the same reviewed revision.

To post as an organization-owned GitHub App, install it on the consumer repository with
**Pull requests: Read and write**. Set the org Actions variable `CODE_REVIEW_APP_CLIENT_ID` and the
org Actions secret `CODE_REVIEW_APP_PRIVATE_KEY` for the selected consumer repositories. Add
`publisher_app_slug` under the caller job's `with` and pass the private key in the job's `secrets` map.

```yaml
    with:
      # Include the existing verification inputs here.
      publisher_app_slug: your-review-app
      follow_up_command: /code-review
    secrets:
      CODE_REVIEW_APP_PRIVATE_KEY: ${{ secrets.CODE_REVIEW_APP_PRIVATE_KEY }}
```

Use the slug from the App's GitHub URL, without `[bot]`. The publisher requests a short-lived token for
the calling repository and checks that it belongs to the configured app. If the app is unavailable,
publishing fails. The first review after the switch creates an app-authored summary. Subsequent
reviews update that summary, and earlier GitHub Actions comments retain their original author.
Callers with an empty app slug publish through `github-actions[bot]`.

## 5. Opt in to Jira comments

Set the caller's `jira_project_keys` input to a comma-separated list of approved uppercase Jira project
keys. The publisher uses one issue key from the PR title or source branch. If the key is absent,
ambiguous, outside the list, or moved, Jira publishing is skipped. The opt-in applies to successful
GitHub publications of automatic decisions. PR follow-up replies stay on GitHub.

In the calling repository's Actions settings, add `CODE_REVIEW_JIRA_CLOUD_ID` as a variable. Create a
scoped API token for a dedicated Atlassian service account with `read:jira-user`, `read:jira-work`, and
`write:jira-work`. Grant the account **Browse Projects**, **Add Comments**, and **Edit Own Comments**
in the approved Jira projects. Save the token as the repository Actions secret
`CODE_REVIEW_JIRA_API_TOKEN` and explicitly pass that named secret to the reusable workflow. The
token authenticates only the Jira publishing job. See [Atlassian service account tokens](https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/).

```yaml
    with:
      # Include the existing verification inputs here.
      jira_project_keys: ENG
    secrets:
      CODE_REVIEW_JIRA_API_TOKEN: ${{ secrets.CODE_REVIEW_JIRA_API_TOKEN }}
```

Jira receives the advisory decision, commit, short summary, human checks, and GitHub review link.
The publisher updates the same account's comment for that PR as the review changes. Jira publishing
errors are visible in the Jira job and leave the GitHub review available. The publisher does not
transition issues.

## 6. Run a hosted smoke test

1. Open a same-repository PR with a small synthetic change and explicit acceptance criteria. Verify the project checks and artifact names. Confirm that the bot comment and decision artifact refer to the current head, base and merge candidate.
2. Post `/code-review In two paragraphs, explain what a human should verify.` from an account with repository write access. Use the configured command if it differs. Verify both paragraphs appear in a linked reply and the review decision stays in place. If the caller uses an app, verify both comments show that app as the author.
3. Push a fix or update to the same PR. Check that the review comment updates for the new revision. Test a missing artifact or failing verification and confirm that the workflow requests human review. Confirm that spend appears under the project's OpenAI API project.

Keep private inputs, customer records and credentials out of the change, PR description and review questions. Show only approved data in source context. Disable `CODEX_REVIEW_ENABLED` to stop new review calls. Update shared workflow pins through reviewed caller PRs and rerun the smoke test.

For Jira, use a designated test issue in an approved project. Put its key in the PR title, confirm
the ticket receives one comment after GitHub publishing, and push a small update. Verify the same
Jira comment ID now refers to the new revision. A slash-command follow-up should leave the Jira
comment alone.
