"""Exercise the review policy and its handoff boundaries without GitHub or OpenAI."""

import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("codex_review", Path(__file__).parent / "review/review.py")
review = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = review
SPEC.loader.exec_module(review)


class ReviewDecisionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.pr = {
            "number": 17,
            "head": {"sha": "b" * 40, "repo": {"id": 23}, "ref": "feature"},
            "base": {"sha": "a" * 40, "ref": "main"},
            "merge_commit_sha": "c" * 40,
            "body": "Preserve existing behavior",
            "title": "Improve the export path",
            "state": "open",
            "draft": False,
            "changed_files": 1,
        }
        run = {
            "id": 101,
            "run_attempt": 2,
            "pull_requests": [{"number": 17}],
            "head_sha": self.pr["head"]["sha"],
            "head_repository": {"id": 23},
            "path": ".github/workflows/custom-ci.yml",
            "conclusion": "success",
        }
        event = self.root / "event.json"
        event.write_text(json.dumps({"workflow_run": run, "repository": {"id": 23}}))
        env = patch.dict(
            os.environ,
            {
                "GITHUB_EVENT_PATH": str(event),
                "GITHUB_REPOSITORY": "example/service",
                "GITHUB_OUTPUT": str(self.root / "output.txt"),
                "REVIEW_VERIFICATION_WORKFLOW": "custom-ci.yml",
                "REVIEW_VERIFICATION_COMPONENT": "web",
                "REVIEW_REQUIRED_CHECKS": "typecheck,unit",
                "REVIEW_TARGET_BRANCHES": "main,staging",
                "REVIEW_ALLOW_ANY_TARGET_BRANCH": "false",
                "REVIEW_VERIFICATION_POLICY_PATHS": "",
                "REVIEW_PUBLISHER_APP_SLUG": "",
                "REVIEW_AUTHENTICATED_APP_SLUG": "",
                "JIRA_PROJECT_KEYS": "",
                "REVIEW_PROJECT_ROOT": str(self.root),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        (self.root / "AGENTS.md").write_text("Project-specific review requirements.")
        self.prefix = f"verification-web-{'c' * 40}-101-2-"
        self.artifacts = [{"name": self.prefix + check, "expired": False} for check in ("typecheck", "unit")]
        self.file = {
            "filename": "src/module.py",
            "status": "modified",
            "additions": 1,
            "deletions": 1,
            "patch": "@@ -1 +1 @@\n-old\n+new",
        }
        self.directory = self.root / "review"

    def prepare(self, *others):
        self.pr["changed_files"] = 1 + len(others)
        with patch.object(
            review,
            "github",
            side_effect=[
                self.pr,
                [{"artifacts": self.artifacts}],
                [self.file, *others],
                self.pr,
            ],
        ):
            review.prepare(self.directory)
        return json.loads((self.directory / "metadata.json").read_text())

    def test_ready_context_uses_default_policy_and_current_evidence(self):
        metadata = self.prepare()
        self.assertNotIn("handoff", metadata)
        self.assertEqual(metadata["snapshot"]["candidate"], "c" * 40)
        self.assertIn("Codon code review baseline v1", (self.directory / "prompt.md").read_text())
        self.assertIn("Project-specific review requirements.", (self.directory / "prompt.md").read_text())
        self.assertNotIn(self.pr["body"], (self.directory / "prompt.md").read_text())
        self.assertEqual(
            json.loads((self.directory / "candidate.json").read_text())["requirements"], self.pr["body"]
        )

    def test_explicit_staging_target_uses_its_own_merge_candidate(self):
        self.pr["base"]["ref"] = "staging"
        metadata = self.prepare()
        self.assertNotIn("handoff", metadata)
        self.assertEqual(metadata["snapshot"]["target"], "staging")
        self.pr["base"]["ref"] = "main"
        self.assertFalse(review.is_current(self.pr, metadata["snapshot"], ("main", "staging")))

    def test_unlisted_branch_requires_explicit_opt_in(self):
        self.pr["base"]["ref"] = "dev/stacked-feature"
        with patch.object(review, "github", return_value=self.pr):
            review.prepare(self.directory)
        self.assertFalse(self.directory.exists())

        with patch.dict(os.environ, {"REVIEW_ALLOW_ANY_TARGET_BRANCH": "true"}):
            metadata = self.prepare()
        self.assertNotIn("handoff", metadata)
        self.assertEqual(metadata["snapshot"]["target"], "dev/stacked-feature")

    def test_any_branch_keeps_open_ready_and_current_revision_checks(self):
        self.pr["base"]["ref"] = "dev/stacked-feature"
        with patch.dict(os.environ, {"REVIEW_ALLOW_ANY_TARGET_BRANCH": "true"}):
            branches = review.ReviewProfile.load().branches
        snapshot = review.revision(self.pr)
        self.assertTrue(review.is_current(self.pr, snapshot, branches))
        for change in ("closed", "draft", "retargeted", "rebased"):
            with self.subTest(change=change):
                current = deepcopy(self.pr)
                if change == "closed":
                    current["state"] = "closed"
                if change == "draft":
                    current["draft"] = True
                if change == "retargeted":
                    current["base"]["ref"] = "dev/another-target"
                if change == "rebased":
                    current["base"]["sha"] = "d" * 40
                self.assertFalse(review.is_current(current, snapshot, branches))

    def test_invalid_any_branch_input_is_rejected(self):
        with (
            patch.dict(os.environ, {"REVIEW_ALLOW_ANY_TARGET_BRANCH": "yes"}),
            self.assertRaisesRegex(ValueError, "allow_any_target_branch"),
        ):
            review.ReviewProfile.load()

    def test_invalid_profile_cannot_bypass_required_checks(self):
        for required in ("", "unit,unit", "unit,*"):
            with (
                self.subTest(required=required),
                patch.dict(os.environ, {"REVIEW_REQUIRED_CHECKS": required}),
                self.assertRaises(ValueError),
            ):
                review.ReviewProfile.load()

    def test_verification_policy_requires_all_files_to_match_trusted_regular_files(self):
        paths = [".github/workflows/custom-ci.yml", "scripts/qa/qa.py", "scripts/qa/checks.toml"]
        trusted = "a" * 40
        candidate = self.pr["merge_commit_sha"]
        tree = {
            "truncated": False,
            "tree": [
                {"path": path, "type": "blob", "mode": "100644", "sha": "d" * 40}
                for path in paths
            ],
        }
        env = {
            "GITHUB_SHA": trusted,
            "REVIEW_VERIFICATION_POLICY_PATHS": f"{paths[0]},{paths[1]}\n{paths[2]}",
        }
        cases = {
            "matching": tree,
            "modified": {**tree, "tree": [{**tree["tree"][0], "sha": "e" * 40}, *tree["tree"][1:]]},
            "missing": {**tree, "tree": tree["tree"][1:]},
            "symlink": {**tree, "tree": [{**tree["tree"][0], "mode": "120000"}, *tree["tree"][1:]]},
            "truncated": {**tree, "truncated": True},
            "unreadable": subprocess.CalledProcessError(1, "gh"),
        }
        for case, candidate_tree in cases.items():
            with self.subTest(case=case), patch.dict(os.environ, env):
                directory = self.root / case
                responses = [self.pr, tree, candidate_tree]
                if case == "matching":
                    responses += [[{"artifacts": self.artifacts}], [self.file], self.pr]
                with patch.object(review, "github", side_effect=responses) as github:
                    review.prepare(directory)
                    self.assertEqual(
                        [call.args[0] for call in github.call_args_list[1:3]],
                        [
                            f"repos/example/service/git/trees/{trusted}?recursive=1",
                            f"repos/example/service/git/trees/{candidate}?recursive=1",
                        ],
                    )
                metadata = json.loads((directory / "metadata.json").read_text())
                if case == "matching":
                    self.assertNotIn("handoff", metadata)
                    self.assertTrue((directory / "candidate.json").exists())
                else:
                    self.assertIn("verification files could not be matched", metadata["handoff"])
                    self.assertFalse((directory / "candidate.json").exists())

    def test_invalid_verification_policy_paths_are_rejected(self):
        for paths in ("/scripts/qa.py", "scripts/../qa.py", "scripts/*", "scripts/qa.py,scripts/qa.py"):
            with (
                self.subTest(paths=paths),
                patch.dict(os.environ, {"REVIEW_VERIFICATION_POLICY_PATHS": paths}),
                self.assertRaisesRegex(ValueError, "verification_policy_paths"),
            ):
                review.ReviewProfile.load()

    def test_missing_candidate_evidence_defers_review(self):
        self.artifacts.pop()
        metadata = self.prepare()
        self.assertIn("evidence is missing", metadata["handoff"])
        self.assertFalse((self.directory / "candidate.json").exists())

    def test_policy_change_and_partial_patch_are_human_handoffs(self):
        self.file["filename"] = ".github/verification/review/baseline-v1.md"
        self.assertIn("policy", self.prepare()["handoff"])
        self.directory = self.root / "truncated"
        self.file["filename"] = "src/module.py"
        self.file["additions"] = 2
        self.assertIn("complete textual diff", self.prepare()["handoff"])

    def change(self, filename, patch="@@ -1 +1 @@\n-old\n+new", **values):
        return {**self.file, "filename": filename, "patch": patch, **values}

    def decide(self, metadata, decision, *findings):
        """Run the steps after the model with a valid answer, and return what they publish."""
        answer = {"decision": decision, "summary": "The export change is covered.", "findings": list(findings)}
        (self.directory / "result.json").write_text(json.dumps(answer))
        (self.root / "output.txt").write_text("")
        env = {
            "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
            "GITHUB_RUN_ID": "7",
            "MODEL_OUTCOME": "success",
            "JIRA_PROJECT_KEYS": "AS",
        }
        with patch.dict(os.environ, env):
            review.finish(self.directory)
        output = dict(line.split("=", 1) for line in (self.root / "output.txt").read_text().splitlines())
        return output["decision"], json.loads(base64.b64decode(output["publication"]))

    def test_a_mixed_change_is_read_without_the_files_a_human_owns(self):
        token = "@@ -1 +1 @@\n-old\n+token = '" + "x" * 20 + "'"
        metadata = self.prepare(
            self.change(".github/workflows/deploy.yml"),
            self.change("src/moved.py", previous_filename="config/.env.example"),
            self.change("src/logo.py", additions=9),
            self.change("src/settings.py", token),
        )
        self.assertNotIn("handoff", metadata)
        material = (self.directory / "candidate.json").read_text()
        context = json.loads(material)
        self.assertEqual([item["filename"] for item in context["changes"]], ["src/module.py"])
        reasons = {item["path"]: item["reason"] for item in context["not_shown"]}
        self.assertEqual(
            reasons,
            {
                ".github/workflows/deploy.yml": "workflow, policy, or credential-related file",
                "src/moved.py": "workflow, policy, or credential-related file",
                "src/logo.py": "no complete textual diff",
                "src/settings.py": "credential-like text",
            },
        )
        self.assertNotIn("x" * 20, material)
        self.assertIn("withheld from you", (self.directory / "prompt.md").read_text())

    def test_files_left_out_always_need_a_human_and_are_listed(self):
        metadata = self.prepare(self.change(".github/workflows/deploy.yml"))
        decision, publication = self.decide(metadata, review.PASS)
        self.assertEqual(decision, review.HUMAN)
        self.assertIn("raised no concern in the 1 files it read", publication["jira_review"]["summary"])
        self.assertIn("Not read by Codex, review by hand** (1 changed files)", publication["body"])
        self.assertIn(review.markdown(".github/workflows/deploy.yml"), publication["body"])
        self.assertIn("Review the 1 changed files", publication["jira_review"]["human_checks"][-1])
        evidence = json.loads((self.directory / "decision.json").read_text())
        self.assertEqual(evidence["left_out"], metadata["left_out"])

    def test_a_change_read_in_full_can_still_pass(self):
        decision, publication = self.decide(self.prepare(), review.PASS)
        self.assertEqual(decision, review.PASS)
        self.assertNotIn("Not read by Codex", publication["body"])
        self.assertNotIn("withheld", (self.directory / "prompt.md").read_text())

    def test_a_large_change_is_read_up_to_the_limit_source_first(self):
        def big(name, size):
            return self.change(name, "@@ -1 +1 @@\n-old\n+" + "é" * (size // 2))

        self.prepare(
            big("docs/guide.md", 40_000), big("tests/test_export.py", 40_000), big("src/export.py", 40_000),
            big("src/huge.py", 120_000),
        )
        material = (self.directory / "candidate.json").read_bytes()
        context = json.loads(material)
        self.assertLessEqual(len(material), review.MODEL_LIMIT)
        self.assertEqual(
            [item["filename"] for item in context["changes"]],
            ["src/module.py", "src/export.py", "tests/test_export.py"],
        )
        self.assertEqual({item["path"] for item in context["not_shown"]}, {"src/huge.py", "docs/guide.md"})

    def test_a_reply_says_when_it_did_not_see_every_file(self):
        metadata = {**self.prepare(self.change("AGENTS.md")), "question_id": 42}
        output = self.root / "answer.json"
        output.write_text(json.dumps({"answer": "Run the retry test."}))
        self.assertIn("does not cover 1 changed files", review.render_reply(metadata, output, True))

    def test_credential_like_text_in_the_description_still_hands_off(self):
        self.pr["body"] = "password = 'synthetic-value-only'"
        self.assertIn("credential-like", self.prepare()["handoff"])

    def test_strict_decisions_and_provider_failure(self):
        output = self.root / "model.json"
        metadata = {"files": ["src/module.py"]}
        output.write_text(
            json.dumps({"decision": review.PASS, "summary": "Ready for testing", "findings": []})
        )
        self.assertEqual(review.classify(metadata, output, True)["decision"], review.PASS)
        self.assertEqual(review.classify(metadata, output, False)["decision"], review.HUMAN)

        finding = {
            "rule": "REQUIREMENTS",
            "path": "src/module.py",
            "impact": "An export may be skipped",
            "human_check": "Verify a retry after the first write commits",
        }
        model = {"decision": review.HUMAN, "summary": "Validate the retry behavior", "findings": [finding]}
        self.assertTrue(review.valid_result(model, metadata["files"]))
        finding["path"] = "unrelated.py"
        self.assertFalse(review.valid_result(model, metadata["files"]))
        model["findings"] = []
        self.assertFalse(review.valid_result(model, metadata["files"]))

    def test_edited_requirements_or_base_supersedes_review(self):
        snapshot = review.revision(self.pr)
        for change in ("body", "title", "base"):
            with self.subTest(change=change):
                current = deepcopy(self.pr)
                current[change] = {"sha": "d" * 40, "ref": "main"} if change == "base" else "Revised"
                self.assertFalse(review.is_current(current, snapshot, ("main", "staging")))

    def test_model_text_cannot_create_a_user_mention_or_hidden_marker(self):
        self.assertNotIn("@", review.markdown("@someone"))
        self.assertNotIn("<!--", review.markdown(review.MARKER))

    def discussion(self):
        return {
            "action": "created",
            "issue": {"number": 17, "pull_request": {"url": "ignored"}},
            "comment": {
                "id": 42,
                "user": {"type": "User", "login": "reviewer"},
                "body": "/code-review Which retry test should I run?",
            },
            "repository": {"id": 23},
        }

    def test_follow_up_rejects_read_only_user_and_ignores_bot_and_issue_comments(self):
        event = self.discussion()
        with patch.object(review, "github", return_value={"permission": "read"}) as github:
            self.assertIsNone(
                review.question_from_event(event, "example/service", review.ReviewProfile.load().command)
            )
            github.assert_called_once()
        event["comment"]["user"]["type"] = "Bot"
        with patch.object(review, "github") as github:
            self.assertIsNone(
                review.question_from_event(event, "example/service", review.ReviewProfile.load().command)
            )
            event["comment"]["user"]["type"] = "User"
            event["issue"].pop("pull_request")
            self.assertIsNone(
                review.question_from_event(event, "example/service", review.ReviewProfile.load().command)
            )
            github.assert_not_called()

    def test_custom_command_controls_new_questions(self):
        with (
            patch.dict(os.environ, {"REVIEW_FOLLOW_UP_COMMAND": "/ask-review"}),
            patch.object(review, "github", return_value={"permission": "write"}) as github,
        ):
            command = review.ReviewProfile.load().command
            event = self.discussion()
            self.assertIsNone(review.question_from_event(event, "example/service", command))
            event["comment"]["body"] = "/ask-reviewer What should I check?"
            self.assertIsNone(review.question_from_event(event, "example/service", command))
            github.assert_not_called()
            event["comment"]["body"] = "/ask-review What should I check?"
            question = review.question_from_event(event, "example/service", command)
            self.assertEqual(question["text"], "What should I check?")

    def test_invalid_command_is_rejected(self):
        for command in ("", "ask-review", "/ask review"):
            with (
                self.subTest(command=command),
                patch.dict(os.environ, {"REVIEW_FOLLOW_UP_COMMAND": command}),
                self.assertRaisesRegex(ValueError, "follow_up_command"),
            ):
                review.ReviewProfile.load()

    def test_history_accepts_legacy_and_app_replies_for_current_revision(self):
        snapshot = review.revision(self.pr)
        marker = review.context_marker(snapshot)
        comments = [
            {"id": 41, "user": {"login": "reviewer"}, "body": "/codex-review Which test?"},
            {"id": 43, "user": {"login": "reviewer"}, "body": "/ask-review Which fixture?"},
        ]
        for reply_id, question_id, author in (
            (42, 41, "github-actions[bot]"),
            (44, 43, "codon-review[bot]"),
            (45, 43, "another-bot[bot]"),
        ):
            reply = f"<!-- codon-review-reply:{question_id} -->\n{marker}\nAnswer {reply_id}"
            comments.append({"id": reply_id, "user": {"login": author}, "body": reply})
        with patch.object(review, "github", return_value=[comments]):
            history = review.conversation_history("example/service", snapshot, "codon-review[bot]")
        self.assertEqual([item["question"] for item in history], ["Which test?", "Which fixture?"])

    def test_follow_up_uses_current_evidence_and_publishes_without_a_decision(self):
        self.pr["base"]["ref"] = "dev/stacked-feature"
        any_branch = patch.dict(os.environ, {"REVIEW_ALLOW_ANY_TARGET_BRANCH": "true"})
        any_branch.start()
        self.addCleanup(any_branch.stop)
        event = self.discussion()
        Path(os.environ["GITHUB_EVENT_PATH"]).write_text(json.dumps(event))
        runs = {
            "workflow_runs": [
                {"id": 101, "run_attempt": 2, "pull_requests": [{"number": 17}], "conclusion": "success"}
            ]
        }
        matching = {
            "id": 41,
            "user": {"login": "github-actions[bot]"},
            "body": f"{review.MARKER}\n{review.context_marker(review.revision(self.pr))}\nCurrent review",
        }
        outdated = {
            "id": 40,
            "user": {"login": "github-actions[bot]"},
            "body": f"{review.MARKER}\nOutdated review",
        }
        with patch.object(
            review,
            "github",
            side_effect=[
                {"permission": "write"},
                self.pr,
                runs,
                [{"artifacts": self.artifacts}],
                [self.file],
                [[outdated, matching]],
                self.pr,
            ],
        ):
            review.prepare(self.directory)
        context = json.loads((self.directory / "candidate.json").read_text())
        self.assertEqual(context["question"], "Which retry test should I run?")
        self.assertEqual(context["previous_conversation"], [{"review": matching["body"]}])
        schema = json.loads((self.directory / "schema.json").read_text())
        self.assertEqual(schema["required"], ["answer"])
        (self.directory / "result.json").write_text(
            json.dumps({"answer": "Verify a retry after commit.\n\nThen check idempotency."})
        )
        with patch.dict(
            os.environ, {"GITHUB_STEP_SUMMARY": str(self.root / "summary"), "MODEL_OUTCOME": "success"}
        ):
            review.finish(self.directory)
        self.assertFalse((self.directory / "decision.json").exists())
        summary = (self.root / "summary").read_text()
        self.assertIn("<!-- codon-review-reply:42 -->", summary)
        self.assertIn(review.markdown("Verify a retry after commit.\n\nThen check idempotency."), summary)
        publication = next(
            line.split("=", 1)[1]
            for line in (self.root / "output.txt").read_text().splitlines()
            if line.startswith("publication=")
        )
        with (
            patch.dict(os.environ, {"PUBLICATION": publication}),
            patch.object(
                review, "github", side_effect=[event["comment"], [[matching]], self.pr, {}]
            ) as github,
        ):
            review.publish()
            self.assertEqual(github.call_args.kwargs["method"], "POST")
            self.assertIn("#issuecomment-42", github.call_args.kwargs["body"]["body"])

    def test_publication_updates_one_bot_comment_and_skips_a_superseded_review(self):
        request = {"snapshot": review.revision(self.pr), "body": review.MARKER + "\nCurrent review"}
        previous = {
            "id": 41,
            "user": {"login": "github-actions[bot]"},
            "body": review.MARKER + "\nOld review",
        }
        publication = base64.b64encode(json.dumps(request).encode()).decode()
        with patch.dict(os.environ, {"PUBLICATION": publication}):
            with patch.object(review, "github", side_effect=[[[previous]], self.pr, {}]) as github:
                review.publish()
                github.assert_called_with(
                    "repos/example/service/issues/comments/41",
                    method="PATCH",
                    body={"body": request["body"]},
                )
            self.pr["head"]["sha"] = "d" * 40
            with patch.object(review, "github", side_effect=[[[previous]], self.pr]) as github:
                review.publish()
                self.assertEqual(github.call_count, 2)

    def test_app_creates_its_summary_then_updates_it(self):
        request = {"snapshot": review.revision(self.pr), "body": review.MARKER + "\nCurrent review"}
        legacy = {"id": 41, "user": {"login": "github-actions[bot]"}, "body": request["body"]}
        app_comment = {**legacy, "id": 42, "user": {"login": "codon-review[bot]"}}
        publication = base64.b64encode(json.dumps(request).encode()).decode()
        with patch.dict(
            os.environ,
            {
                "PUBLICATION": publication,
                "REVIEW_PUBLISHER_APP_SLUG": "codon-review",
                "REVIEW_AUTHENTICATED_APP_SLUG": "codon-review",
            },
        ):
            with patch.object(review, "github", side_effect=[[[legacy]], self.pr, {}]) as github:
                review.publish()
                github.assert_called_with(
                    "repos/example/service/issues/17/comments?per_page=100",
                    method="POST",
                    body={"body": request["body"]},
                )
            with patch.object(review, "github", side_effect=[[[legacy, app_comment]], self.pr, {}]) as github:
                review.publish()
                github.assert_called_with(
                    "repos/example/service/issues/comments/42",
                    method="PATCH",
                    body={"body": request["body"]},
                )

    def test_configured_app_requires_a_matching_installation_token(self):
        with (
            patch.dict(os.environ, {"REVIEW_PUBLISHER_APP_SLUG": "codon-review"}),
            patch.object(review, "github") as github,
            self.assertRaisesRegex(ValueError, "installation token"),
        ):
            review.publish()
        github.assert_not_called()

    def test_jira_issue_keys_require_one_allowed_destination(self):
        for title, branch, expected in (
            ("CCE-42 Document the checks", "codex/CCE-42-docs", "CCE-42"),
            ("Document the checks", "codex/CCE-42-docs", "CCE-42"),
            ("Document the checks", "codex/docs", None),
            ("CC-42 Document the checks", "codex/docs", None),
            ("CCE-42 Document the checks", "codex/CCE-43-docs", None),
            ("CCE-42 fits CC-99", "codex/docs", None),
        ):
            with self.subTest(title=title, branch=branch):
                self.pr["title"] = title
                self.pr["head"]["ref"] = branch
                self.assertEqual(review.jira_issue_key(self.pr, "CCE"), expected)

    def jira_publication(self):
        self.pr["title"] = "CCE-42 Document the checks"
        payload = {
            "snapshot": review.revision(self.pr),
            "jira_review": {
                "decision": review.HUMAN,
                "summary": "Verify retry behavior",
                "human_checks": ["Run the retry test after the write commits"],
            },
        }
        return {
            "PUBLICATION": base64.b64encode(json.dumps(payload).encode()).decode(),
            "REVIEW_COMMENT_ID": "41",
            "JIRA_PROJECT_KEYS": "CCE",
        }

    def test_jira_creates_then_updates_only_its_own_comment_after_pagination(self):
        self.pr["base"]["ref"] = "dev/stacked-feature"
        env = {**self.jira_publication(), "REVIEW_ALLOW_ANY_TARGET_BRANCH": "true"}
        marker = review.jira_paragraph("Codex advisory review for example/service#17")
        old_body = {"type": "doc", "version": 1, "content": [marker, review.jira_paragraph("Old revision")]}
        same_title_by_human = {"id": "12", "author": {"accountId": "human"}, "body": old_body}
        existing = {"id": "13", "author": {"accountId": "reviewer"}, "body": old_body}
        issue = {"key": "CCE-42", "id": "10097"}
        account = {"accountId": "reviewer"}
        path = "issue/10097/comment"
        with (
            patch.dict(os.environ, env),
            patch.object(review, "github", return_value=self.pr),
            patch.object(
                review,
                "jira_request",
                side_effect=[issue, account, {"comments": [same_title_by_human], "total": 1}, {}],
            ) as jira,
        ):
            review.publish_jira()
            document = jira.call_args.kwargs["body"]
            jira.assert_called_with(path, method="POST", body=document)
            self.assertIn("Run the retry test", json.dumps(document))
            self.assertIn("https://github.com/example/service/pull/17#issuecomment-41", json.dumps(document))
            jira.reset_mock()
            jira.side_effect = [
                issue,
                account,
                {"comments": [same_title_by_human], "total": 2},
                {"comments": [existing], "total": 2},
                {},
            ]
            review.publish_jira()
            jira.assert_any_call(f"{path}?startAt=1&maxResults=50")
            jira.assert_called_with(f"{path}/13", method="PUT", body=document)
            jira.reset_mock()
            jira.side_effect = [issue, account, {"comments": [{**existing, **document}], "total": 1}]
            review.publish_jira()
            self.assertEqual(jira.call_count, 3)

    def test_jira_skips_moved_issue_and_stale_revision(self):
        env = self.jira_publication()
        changed = deepcopy(self.pr)
        changed["head"]["sha"] = "e" * 40
        issue = {"key": "CCE-42", "id": "10097"}
        with patch.dict(os.environ, env), patch.object(review, "jira_request") as jira:
            with patch.object(review, "github", return_value=changed):
                review.publish_jira()
            jira.assert_not_called()
            jira.return_value = {"key": "CC-42", "id": "10097"}
            with patch.object(review, "github", return_value=self.pr):
                review.publish_jira()
            jira.assert_called_once_with("issue/CCE-42?fields=project")
            jira.reset_mock()
            jira.side_effect = [issue, {"accountId": "reviewer"}, {"comments": [], "total": 0}]
            with patch.object(review, "github", side_effect=[self.pr, changed]):
                review.publish_jira()
            self.assertEqual(jira.call_count, 3)

    def test_automatic_publication_exposes_jira_data_only_when_enabled(self):
        metadata = self.prepare()
        (self.directory / "result.json").write_text(
            json.dumps({"decision": review.PASS, "summary": "Ready for validation", "findings": []})
        )
        env = {
            "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
            "GITHUB_RUN_ID": "101",
            "MODEL_OUTCOME": "success",
        }
        for projects in ("", "CCE"):
            with (
                self.subTest(projects=projects),
                patch.dict(os.environ, {**env, "JIRA_PROJECT_KEYS": projects}),
            ):
                with patch.object(review, "write_output") as output:
                    review.finish(self.directory)
                    publication = output.call_args.kwargs["publication"]
                payload = json.loads(base64.b64decode(publication))
                self.assertEqual(payload["snapshot"], metadata["snapshot"])
                self.assertEqual("jira_review" in payload, bool(projects))
                if projects:
                    with (
                        patch.dict(os.environ, {"PUBLICATION": publication}),
                        patch.object(review, "github", side_effect=[[], self.pr, {"id": 41}]),
                        patch.object(review, "write_output") as output,
                    ):
                        review.publish()
                    output.assert_called_once_with(review_comment_id="41")
