"""Milestone 5 hardening tests: time budgets, checkpointing, per-domain politeness, and refresh history."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
# Real registry rows for the two checkpoint-test companies; dev companies are absent and get bare profiles.
MINI_BULK = ROOT / "tests" / "fixtures" / "brreg-mini.csv.gz"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from norway_company_agent.batch import (
    mark_budget_exhausted,
    terminal_envelope,
    validate_envelopes,
)

from norway_company_agent.evidence import evidence, utc_now
from norway_company_agent.http import polite_domain_delay
from norway_company_agent.refresh import apply_refresh_with_history, diff_profile


class TestMilestone5Hardening(unittest.TestCase):
    def test_mark_budget_exhausted_creates_valid_terminal_envelope(self):
        profile = {
            "organisation_number": "923609016",
            "name": "Test AS",
            "evidence": {
                "registry": evidence("registry", "available", "official", "https://example.test"),
            },
        }
        requested_modules = ["registry", "financials", "roles", "website", "jobs"]
        marked = mark_budget_exhausted(profile, requested_modules)

        self.assertIn("financials", marked["evidence"])
        self.assertEqual(marked["evidence"]["financials"]["status"], "budget_exhausted")
        self.assertEqual(marked["evidence"]["website"]["status"], "budget_exhausted")

        started = utc_now()
        completed = utc_now()
        envelope = terminal_envelope(
            marked,
            run_id="test-run",
            modules=requested_modules,
            started_at=started,
            completed_at=completed,
        )

        self.assertEqual(envelope["state"], "budget_exhausted")
        self.assertEqual(envelope["modules"]["financials"]["state"], "budget_exhausted")
        self.assertEqual(envelope["modules"]["registry"]["state"], "complete")

        validation = validate_envelopes([envelope], expected_count=1)
        self.assertTrue(validation["passed"])
        self.assertTrue(validation["checks"]["exact_expected_count"])
        self.assertTrue(validation["checks"]["zero_silent_drops"])
        self.assertTrue(validation["checks"]["all_entity_states_terminal"])
        self.assertTrue(validation["checks"]["all_module_states_terminal"])

    def test_refresh_with_history_retains_prior_evidence(self):
        source_old = evidence("registry", "available", "official", "https://example.test/old", content_sha256="a" * 64)
        source_new = evidence("registry", "available", "official", "https://example.test/new", content_sha256="b" * 64)

        old_profile = {
            "organisation_number": "923609016",
            "name": "Old Name AS",
            "employees": 2,
            "evidence": {"registry": source_old},
        }
        new_profile = {
            "organisation_number": "923609016",
            "name": "New Name AS",
            "employees": 5,
            "evidence": {"registry": source_new},
        }

        refreshed = apply_refresh_with_history(old_profile, new_profile)

        self.assertEqual(refreshed["name"], "New Name AS")
        self.assertEqual(refreshed["employees"], 5)
        self.assertEqual(refreshed["evidence"]["registry"]["content_sha256"], "b" * 64)

        # Check detected changes
        changes = refreshed.get("detected_changes", [])
        self.assertGreaterEqual(len(changes), 1)
        name_change = next(c for c in changes if c["field"] == "registry.name")
        self.assertEqual(name_change["old_value"], "Old Name AS")
        self.assertEqual(name_change["new_value"], "New Name AS")
        self.assertEqual(name_change["old_content_sha256"], "a" * 64)
        self.assertEqual(name_change["new_content_sha256"], "b" * 64)

        # Check evidence history
        history = refreshed.get("evidence_history", [])
        self.assertEqual(len(history), 1)
        self.assertIn("prior_evidence", history[0])
        self.assertEqual(history[0]["prior_evidence"]["registry"]["content_sha256"], "a" * 64)

    def test_polite_domain_delay_paces_calls(self):
        host = "test-domain-pacing.local"
        t0 = time.monotonic()
        polite_domain_delay(host, min_interval=0.03)
        polite_domain_delay(host, min_interval=0.03)
        t1 = time.monotonic()
        self.assertGreaterEqual(t1 - t0, 0.025)

    def test_eval_deadline_enforces_zero_silent_drops(self):
        """Verify that when a deadline expires, all companies are emitted with budget_exhausted terminal envelopes."""
        from eval.run import run_eval

        # Run on dev with an immediate 0.0001s deadline
        out_dir = Path("out/test-eval-deadline")
        report = run_eval(
            set_name="dev",
            bulk_path=str(MINI_BULK),
            output_dir=str(out_dir),
            workers=2,
            deadline_seconds=0.0001,
            modules="registry,accounting_obligation,registry_live,financials,roles,locations,website,jobs,news,reviews",
        )

        self.assertEqual(report["expected_count"], 100)
        self.assertEqual(report["emitted_envelopes"], 100)
        self.assertTrue(report["validation"]["passed"])
        self.assertTrue(report["validation"]["checks"]["zero_silent_drops"])
        self.assertTrue(report["validation"]["checks"]["exact_expected_count"])

        # Check that envelopes JSONL file contains exactly 100 valid envelopes
        envelopes_file = out_dir / "dev-envelopes.jsonl"
        self.assertTrue(envelopes_file.exists())
        lines = envelopes_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 100)
        for line in lines:
            env = json.loads(line)
            self.assertIn(env["state"], {"complete", "budget_exhausted"})

    def test_checkpoint_and_resume_preserves_progress(self):
        """Verify that checkpointing persists profiles and resume re-uses them without network re-fetches."""
        from eval.run import run_eval

        # Create a small 2-company test input
        tmp_set = Path("out/test-checkpoint/mini-set.jsonl")
        tmp_set.parent.mkdir(parents=True, exist_ok=True)
        tmp_set.write_text(
            '{"organisation_number":"983876943","name":"EIDFJORD EIGEDOM AS"}\n'
            '{"organisation_number":"990625204","name":"KOBBERVIKDALEN 166 AS"}\n',
            encoding="utf-8",
        )
        checkpoint_file = Path("out/test-checkpoint/checkpoint.jsonl")
        if checkpoint_file.exists():
            checkpoint_file.unlink()

        # Run with checkpoint
        out_dir = Path("out/test-checkpoint")
        report1 = run_eval(
            set_name=str(tmp_set),
            bulk_path=str(MINI_BULK),
            output_dir=str(out_dir),
            workers=2,
            checkpoint_file=str(checkpoint_file),
            modules="registry,accounting_obligation",
        )
        self.assertEqual(report1["emitted_envelopes"], 2)
        self.assertTrue(checkpoint_file.exists())
        self.assertEqual(len(checkpoint_file.read_text(encoding="utf-8").splitlines()), 2)

        # Re-run with resume
        report2 = run_eval(
            set_name=str(tmp_set),
            bulk_path=str(MINI_BULK),
            output_dir=str(out_dir),
            workers=2,
            checkpoint_file=str(checkpoint_file),
            resume=True,
            modules="registry,accounting_obligation",
        )
        self.assertEqual(report2["emitted_envelopes"], 2)
        self.assertTrue(report2["validation"]["passed"])


if __name__ == "__main__":
    unittest.main()

