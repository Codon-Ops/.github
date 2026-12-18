# Enable advisory Codex review in a Codon repository

The [shared workflow](../.github/workflows/codex-review-reusable.yml) reviews a PR after its verification workflow completes. It posts one revision-bound `PASS` or `HUMAN_REVIEW_REQUIRED` comment and answers `/code-review` questions from humans with repository write access. A human decides whether to merge.

For a new repository, start with the [greenfield walkthrough](advisory-code-review-greenfield.md). It includes a copyable PR verification workflow and the matching caller settings.

## 1. Connect the project's verification workflow

Use the project's existing lint, build and test tools. Run its verification on the `pull_request` event so the revision checked is the GitHub merge candidate. Keep the verification job names and artifacts stable. Publish one evidence artifact per required check, using this name format.

```text
verification-<component>-<merge-candidate-sha>-<run-id>-<run-attempt>-<check-id>
```

For example, a job checking the `web` component can name its artifact `verification-web-${{ github.sha }}-${{ github.run_id }}-${{ github.run_attempt }}-typecheck`. Upload a small report with the check ID, analyzed revision and result. Use the actual checkout revision and make sure it matches the event's merge candidate. The shared reviewer checks that the verification run succeeded and that every expected, unexpired artifact matches the current candidate and attempt. An incomplete run routes to a human. Evidence from project CI is advisory.

If the existing workflow runs only on manual dispatch, on a push, or as part of deployment, add a separate PR verification workflow. Check out the merge candidate on `pull_request`, including `synchronize` for new commits. Reuse the project's offline checks where they fit. Run with read-only repository access and without cloud credentials. Keep deployment dependencies and required merge checks out of the initial advisory rollout.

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

GitHub needs the caller on the default branch to receive `workflow_run` and `issue_comment` events. Review starts for eligible same-repository, non-draft PRs after their verification finishes. The target branch can differ from the default branch if the PR target is listed by both workflows and has the verification workflow. A new commit to the same PR reruns verification and produces a fresh decision, including after `HUMAN_REVIEW_REQUIRED`. A base-only update can require a fresh PR verification run. Follow-up questions use ordinary PR conversation comments.

To review any PR target in a repository, set `allow_any_target_branch: true` under the caller's `with` block and remove the target branch filter from the PR verification trigger. The input defaults to `false`, which uses the exact names in `target_branches`. Unrestricted targets still require successful verification for the current merge candidate and a same-repository, open, non-draft PR. The caller and its OpenAI identity mapping still use the default branch.

When verification must follow the default branch's workflow and planner, list their files and trusted dependencies in `verification_policy_paths` as comma- or newline-separated literal paths relative to the repository root. The reviewer compares ordinary-file blob IDs and modes on the merge candidate with the trusted default-branch revision before accepting evidence. A change, missing file, or failed lookup routes to human review. This also applies to differences inherited from the PR's base branch. The input defaults to an empty list.

### Scope what Codex receives

`source_paths` controls the supporting files checked out from the trusted default branch. The reviewer separately gathers the current PR title, description, and diff. For a follow-up it also gathers the question and relevant conversation. Use synthetic examples and keep credentials, customer records, and regulated data out of all of those inputs. For narrow pilots, combine the verification workflow's path trigger with a full candidate-diff check that fails when the PR also changes a file outside the approved paths. A path trigger alone can start a run for a mixed-scope PR. The reviewer routes failed or missing verification evidence to a human.

### What Codex reads in a large or mixed PR

Some changed files are kept from the model. These are workflow, policy and credential-related files, files with credential-like text, files without a complete text diff, and files that do not fit the context limit. When a PR does not fit, source files go first, then tests, then documentation and lock files.

Codex reviews the remaining files. The comment lists the files it did not read with the reason for each, and the decision is always `HUMAN_REVIEW_REQUIRED` while that list has an entry. When nothing is left to read, or the PR changes more than 100 files, the whole change goes to a human as before.

### Check credential isolation

Keep the PR verification job free of deployment credentials and OIDC write access. The review job needs `id-token: write` for OpenAI. If the repository also uses OIDC for deployment, have the deployment owner verify the active cloud role trust before enabling the review job. A trust rule that accepts the repository and default branch alone can cover more workflows than the deployment job. Verify isolation in the cloud provider's live role policy. Coordinate changes to repository-wide subject customization with the deployment owner because they can affect existing OIDC consumers. [GitHub's OIDC guidance for AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)

## 3. Configure OpenAI workload identity and GitHub variables

Create or select a dedicated OpenAI API project for the consuming repository. In OpenAI Platform, go to **Organization settings → Security → Workload Identity Provider** and open the existing GitHub provider. Create a mapping to a dedicated service account in the repo's project, with **Restricted** permissions and **Write** on **Model capabilities → Responses**.

- **Issuer** `https://token.actions.githubusercontent.com`
- **Audience** `https://api.openai.com` by default in this workflow. Use the audience configured on the provider.
- **Mapping claims** Match all three rows to the consuming repository and caller. The example assumes a default branch of `main`.

| Claim | Example value |
| --- | --- |
| `repository` | `Codon-Ops/example-project` |
| `ref` | `refs/heads/main` |
| `workflow_ref` | `Codon-Ops/example-project/.github/workflows/codex-review.yml@refs/heads/main` |

On GitHub, go to the repository's **Settings → Secrets and variables → Actions → Variables**.

| Variable | Value |
| --- | --- |
| `OPENAI_IDENTITY_PROVIDER_ID` | ID of the GitHub workload identity provider |
| `OPENAI_SERVICE_ACCOUNT_ID` | Service account's user ID from the OpenAI project's Members page |
| `OPENAI_WIF_AUDIENCE` | Exact provider audience if it differs from the default |
| `CODEX_REVIEW_MODEL` | A model enabled for the API project. This workflow uses medium reasoning effort. |
| `CODEX_REVIEW_ENABLED` | `false` during setup. Set to `true` after the caller is on the default branch and you're ready for the hosted test. |

OIDC uses short-lived OpenAI access tokens. The provider and service account IDs are configuration values and belong in Actions variables.

The caller claims still identify the consuming repository and workflow path when the job is implemented in a reusable workflow. To restrict a new mapping to a particular shared release as well, match `job_workflow_ref` to the observed shared workflow claim. Coordinate any such condition with pin upgrades. Project-level cost attribution follows the OpenAI API project that owns the service account.

For exact steps, see [OpenAI workload identity for GitHub Actions](https://developers.openai.com/api/docs/guides/workload-identity-federation/github-actions) and [GitHub OIDC with reusable workflows](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-with-reusable-workflows).

## 4. Configure the comment author and command

By default, replies use the slash command `/code-review` followed by a space and a question. Set the
`follow_up_command` input to choose a different command, such as `/ask-review`. Use lowercase letters,
digits, and hyphens after the leading slash. An existing caller can set `/codex-review` explicitly
when it upgrades. The command is checked on new comments, and replies from earlier commands can
still provide context for the same reviewed revision.

To post as the organization-owned GitHub App, include the consuming repository in the Codon Code Review Bot installation. Verify **Pull requests: Read and write**. Add `publisher_app_slug` under the caller job's `with` and pass the private key in the job's `secrets` map.

| GitHub Actions setting | Type | Value |
| --- | --- | --- |
| `CODE_REVIEW_APP_CLIENT_ID` | Variable | The App's client ID from its GitHub settings |
| `CODE_REVIEW_APP_PRIVATE_KEY` | Secret | The complete App PEM, including its BEGIN and END lines |

For each setting, verify that the consuming repository is included in the organization setting's access policy. A public-only setting is unavailable to private repositories. If the organization plan or policy prevents sharing it with the private repo, add it at the repository level. Check both the installation and the credentials before enabling the pilot. [GitHub Actions secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)

```yaml
    with:
      # Include the existing verification inputs here.
      publisher_app_slug: codon-code-review-bot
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

Set the repository Actions variable `CODE_REVIEW_JIRA_PROJECT_KEYS` to a comma-separated list of approved uppercase Jira project keys and pass it as the caller's `jira_project_keys` input. For a single approved project, set one key, such as `ENG`. The publisher uses one issue key from the PR title or source branch. If the key is absent,
ambiguous, outside the list, or moved, Jira publishing is skipped. The opt-in applies to successful
GitHub publications of automatic decisions. PR follow-up replies stay on GitHub.

In the calling repository's Actions settings, add `CODE_REVIEW_JIRA_CLOUD_ID` as a variable. Create a
scoped API token for a dedicated Atlassian service account with `read:jira-user`, `read:jira-work`, and
`write:jira-work`. Grant the account **Browse Projects**, **Add Comments**, and **Edit Own Comments**
in the approved Jira projects. Save the token as the repository Actions secret
`CODE_REVIEW_JIRA_API_TOKEN` and explicitly pass that named secret to the reusable workflow. The
token authenticates only the Jira publishing job. The same service account can serve another repo if it has the required access to that Jira project. You can create a separate scoped token for the new repo while existing tokens continue to work until revoked or expired. Save the new token in the approved credential manager when it is displayed. [Atlassian service account tokens](https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/)

```yaml
    with:
      # Include the existing verification inputs here.
      jira_project_keys: ${{ vars.CODE_REVIEW_JIRA_PROJECT_KEYS }}
    secrets:
      CODE_REVIEW_JIRA_API_TOKEN: ${{ secrets.CODE_REVIEW_JIRA_API_TOKEN }}
```

Jira receives the advisory decision, commit, short summary, human checks, and GitHub review link.
The publisher updates the same account's comment for that PR as the review changes. Jira publishing
errors are visible in the Jira job and leave the GitHub review available. The publisher does not
transition issues.

## 6. Run a hosted smoke test

1. Open a same-repository PR that is ready for review. Use a small synthetic change and explicit acceptance criteria. Verify that opening it starts checks, the expected evidence artifacts exist, and the advisory comment and decision artifact identify the current head, base, and merge candidate.
2. Push a second eligible commit to the same PR. Verify that the original advisory comment ID now identifies the new head. A fresh decision may still require human review.
3. From an account with repository write access, post `/code-review In two paragraphs, explain what a human should verify.` or use the configured command. Confirm the separate reply links to the question, names the latest head, and leaves the advisory comment intact. If the caller uses an App, verify its authorship of both comments.
4. Exercise a human handoff with a synthetic failed check or missing evidence. Confirm that the reviewer provides a next step, then push a correction and confirm it reevaluates the latest revision. For changes that need the owning team's judgment, record the human verification on the PR. A `PASS` decision signals readiness for testing and validation. A human decides whether to merge.
5. Check that model usage appears under the dedicated OpenAI API project.

Keep private inputs, customer records and credentials out of the change, PR description and review questions. Show only approved data in source context. Disable `CODEX_REVIEW_ENABLED` to stop new review calls. Update shared workflow pins through reviewed caller PRs and rerun the smoke test.

For Jira, use a designated test issue in an approved project and put its key in the PR title. Record the ticket's starting comment count. After the first automatic review, record the new Jira comment ID. After the second push, verify the same ID refers to the new commit and there is still one comment for that PR. After the slash-command reply, compare the Jira comment count, body, and update timestamp to the previous snapshot. The follow-up run should show the Jira job as skipped.

## Troubleshoot a pilot

| Symptom | Check |
| --- | --- |
| No verification run | Check the PR's target branch, changed paths, and the workflow's `pull_request` activity filters. |
| Verification ran but review was skipped | Check the enable flag, caller on the default branch, workflow display name and filename, PR readiness, same-repository head, and configured target branch. |
| Human handoff after passing checks | Compare the uploaded artifact names with the exact merge candidate, verification run and attempt, component, and required check IDs. Confirm the current candidate still matches the run. |
| OpenAI authentication or model failure | Compare the provider audience and mapping claims, the service account ID and permissions, and the API project's enabled model with the caller's settings. |
| App publishing fails | Check app installation, pull-request permissions, and whether both the client ID variable and PEM secret are available to the private repo. |
| Jira publication is skipped or fails | Check the allowed issue key, current GitHub advisory publication, cloud ID, token scopes and expiry, and service-account access to that issue. Slash-command runs skip this job by design. |
