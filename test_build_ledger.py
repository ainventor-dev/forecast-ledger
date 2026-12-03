import contextlib
import csv
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from build_ledger import FIELDS, load_rows, main, write_bundle

PUBLIC_FILES = ("ledger.csv", "scoreboard.md", "reliability.svg")
BANNED = re.compile(r"espn|draftkings|draft kings|fanduel|moneyline|market", re.IGNORECASE)
HERE = Path(__file__).resolve().parent
EVENT_ID = "401856874"


def leaky_row():
    """A ledger row carrying every kind of third-party field the real ledger has."""
    link = f"https://www.espn.com/college-football/game/_/gameId/{EVENT_ID}"
    return {
        "id": f"cfb-2026-espn-{EVENT_ID}", "espn_event_id": EVENT_ID,
        "model": "cfb-elo-wiki-v1", "domain": "cfb", "agent": "private-agent",
        "question": "Will Houston beat Baylor on 2026-11-28?",
        "made_at": "2026-11-26T23:56:22+00:00", "starts_at": "2026-11-29T02:30:00+00:00",
        "probability": 0.8, "market_probability": 0.6123,
        "market": {"provider": "DraftKings", "field": "close", "home_moneyline": "-198",
                   "away_moneyline": "+164", "captured_at": "2026-11-26T23:56:22+00:00",
                   "source": link},
        "market_brier": 0.150265, "basis": "Independent Elo from ESPN",
        "outcome": 1, "status": "resolved", "resolved_at": "2026-11-29T06:00:00Z",
        "resolution_source": link, "resolved_source": link,
    }


class BuildLedgerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.out = self.root / "output"

    def source(self, *rows):
        source = self.root / "predictions.jsonl"
        source.write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        return source

    def build(self, *rows):
        source = self.source(*rows)
        write_bundle(*load_rows(source), self.out)
        with (self.out / "ledger.csv").open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            self.header = reader.fieldnames
            self.rows = list(reader)
        self.scoreboard = (self.out / "scoreboard.md").read_text(encoding="utf-8")

    def graded(self, **changes):
        # A distinct made_at per call keeps published ids unique.
        self.serial = getattr(self, "serial", 0) + 1
        return {
            "model": "cfb-elo-wiki-v1",
            "question": "Will A beat B on 2026-11-28?",
            "made_at": f"2026-11-26T00:00:{self.serial:02d}Z",
            "probability": 0.8,
            "market_probability": 0.6,
            "outcome": True,
            "resolved_at": "2026-11-28T17:00:00Z",
            **changes,
        }

    def test_void_takes_precedence_over_outcome(self):
        self.build(self.graded(void=True), self.graded(status="void"))
        self.assertEqual([row["outcome"] for row in self.rows], ["void", "void"])
        self.assertIn("| void | 2 |", self.scoreboard)
        self.assertIn("| resolved | 0 |", self.scoreboard)

    def test_graded_with_blank_resolution_is_unstamped(self):
        self.build(self.graded(resolved_at="  "))
        self.assertEqual((self.rows[0]["outcome"], self.rows[0]["resolved_at"]), ("1", ""))
        self.assertIn("| unstamped (graded, no readable resolved_at) | 1 |", self.scoreboard)
        self.assertIn("| resolved | 0 |", self.scoreboard)

    def test_awaiting_has_no_outcome(self):
        self.build(self.graded(outcome=None))
        self.assertEqual((self.rows[0]["outcome"], self.rows[0]["resolved_at"]), ("", ""))
        self.assertIn("| awaiting | 1 |", self.scoreboard)

    def test_unreadable_resolution_text_is_never_published(self):
        self.build(self.graded(resolved_at="per ESPN"))
        self.assertEqual(self.rows[0]["resolved_at"], "")
        self.assertEqual(self.rows[0]["outcome"], "1")

    def test_zero_resolved_writes_all_outputs(self):
        self.build()
        self.assertEqual(self.rows, [])
        self.assertIn("awaiting results", self.scoreboard)
        self.assertNotIn("<circle", (self.out / "reliability.svg").read_text(encoding="utf-8"))

    def test_invalid_probabilities_are_excluded(self):
        invalid = ("0.8", True, -0.1, 1.1, 10**400)
        self.build(*(self.graded(probability=p) for p in invalid), self.graded())
        self.assertIn(f"excluded from scoring: {len(invalid)}.", self.scoreboard)
        self.assertIn("| 1 | 0.0400 | 0.2231 |", self.scoreboard)
        self.assertEqual([row["probability"] for row in self.rows], [""] * 5 + ["0.8"])

    def test_brier_and_log_loss(self):
        # Brier: (.2² + .3²) / 2. Log loss: -ln(.8 * .7) / 2.
        self.build(self.graded(), self.graded(probability=0.3, outcome=0))
        self.assertIn("| 2 | 0.0650 | 0.2899 |", self.scoreboard)

    def assert_public_is_clean(self, directory):
        for name in PUBLIC_FILES:
            text = (directory / name).read_text(encoding="utf-8")
            self.assertIsNone(BANNED.search(text), f"{name}: {BANNED.search(text)}")
            for secret in (EVENT_ID, "0.6123", "0.150265", "-198", "+164", "gameId",
                           "private-agent", "2026-11-29T02:30"):
                self.assertNotIn(secret, text, name)
        with (directory / "ledger.csv").open(encoding="utf-8", newline="") as handle:
            self.assertEqual(csv.DictReader(handle).fieldnames,
                             ["question_id", "question", "probability", "outcome", "resolved_at"])

    def test_public_output_has_no_third_party_field_or_name(self):
        self.build(leaky_row())
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(self.header, FIELDS)
        self.assertRegex(self.rows[0]["question_id"], r"^afl-[0-9a-f]{16}$")
        self.assert_public_is_clean(self.out)

    def test_market_values_do_not_change_public_output(self):
        outputs = []
        for market_p in (0.01, 0.99, None):
            self.build({**leaky_row(), "market_probability": market_p})
            outputs.append([(self.out / name).read_bytes() for name in PUBLIC_FILES])
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0], outputs[2])

    def test_rows_without_an_allowed_model_are_withheld(self):
        copied = {**leaky_row(), "probability": 0.6123, "model": None}
        self.build(leaky_row(), copied, {**copied, "model": "new-model"})
        self.assertEqual([row["probability"] for row in self.rows], ["0.8"])
        self.assertIn("not published (no publishable model): 2.", self.scoreboard)
        self.assert_public_is_clean(self.out)

    def test_earlier_model_rows_are_withheld(self):
        self.build(leaky_row(), {**leaky_row(), "model": "cfb-elo-v1", "probability": 0.7})
        self.assertEqual([row["probability"] for row in self.rows], ["0.8"])
        self.assertIn("Published models: cfb-elo-wiki-v1.", self.scoreboard)

    def test_unsafe_question_text_stops_the_build(self):
        for question in ("Will A beat B on 2026-11-28? (-198)",
                         "See https://example.com",
                         "Will ESPN beat B on 2026-11-28?",
                         "Will DraftKings beat B on 2026-11-28?"):
            with self.subTest(question=question):
                with self.assertRaises(ValueError):
                    self.build({**leaky_row(), "question": question})
                self.assertFalse(self.out.exists())

    def run_main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main([str(arg) for arg in args])

    def test_default_run_writes_only_the_public_files(self):
        self.run_main(self.source(leaky_row()), self.out)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(PUBLIC_FILES))
        self.assert_public_is_clean(self.out)

    def test_private_flag_writes_a_separate_file(self):
        report = self.root / "private" / "comparison.md"
        self.run_main(self.source(leaky_row()), self.out, "--private", report)
        # Brier: model .2² = .04; comparison .3877² = .1503.
        self.assertIn("| Published models | 1 | 0.0400 | 0.1503 |",
                      report.read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(PUBLIC_FILES))
        self.assert_public_is_clean(self.out)

    def test_private_file_is_refused_inside_public_directories(self):
        source = self.source(leaky_row())
        for target in (self.out / "private.md", HERE / "private.md",
                       HERE / "sample-output" / "private.md"):
            with self.subTest(target=target):
                with self.assertRaises(SystemExit):
                    self.run_main(source, self.out, "--private", target)
                self.assertFalse(target.exists())

    def test_committed_sample_output_and_readme_are_clean(self):
        sample = HERE / "sample-output"
        self.assertEqual(sorted(p.name for p in sample.iterdir()), sorted(PUBLIC_FILES))
        self.assert_public_is_clean(sample)
        readme = (HERE / "README.md").read_text(encoding="utf-8")
        self.assertNotRegex(readme, r"(?i)espn|draft\s*kings|fan\s*duel")

if __name__ == "__main__":
    unittest.main()
