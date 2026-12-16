"""Exercise the review policy and its handoff boundaries without GitHub or OpenAI."""

import base64
import importlib.util
import json
import os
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
            "head": {"sha": "b" * 40, "repo": {"id": 23}},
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

    def prepare(self):
        with patch.object(
            review,
            "github",
            side_effect=[
                self.pr,
                [{"artifacts": self.artifacts}],
                [self.file],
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

    def test_invalid_profile_cannot_bypass_required_checks(self):
        for required in ("", "unit,unit", "unit,*"):
            with (
                self.subTest(required=required),
                patch.dict(os.environ, {"REVIEW_REQUIRED_CHECKS": required}),
                self.assertRaises(ValueError),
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
                "body": "/codex-review Which retry test should I run?",
            },
            "repository": {"id": 23},
        }

    def test_follow_up_rejects_read_only_user_and_ignores_bot_and_issue_comments(self):
        event = self.discussion()
        with patch.object(review, "github", return_value={"permission": "read"}) as github:
            self.assertIsNone(review.question_from_event(event, "example/service"))
            github.assert_called_once()
        event["comment"]["user"]["type"] = "Bot"
        with patch.object(review, "github") as github:
            self.assertIsNone(review.question_from_event(event, "example/service"))
            event["comment"]["user"]["type"] = "User"
            event["issue"].pop("pull_request")
            self.assertIsNone(review.question_from_event(event, "example/service"))
            github.assert_not_called()

    def test_follow_up_uses_current_evidence_and_publishes_without_a_decision(self):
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
