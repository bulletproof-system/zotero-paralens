"""Default check-only quality mode uses synthetic text and never invokes an API."""
import asyncio
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker

PROSE = "The experiment analyzes the measured results and compares the values with previous reports from other researchers."


class CheckOnlyTests(unittest.TestCase):
    def check(self, visible, expected_remaining):
        import zstandard
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder)
            before = job / "styles.json.zst"
            middle = job / "translation.json.zst"
            for path, text in [(before, PROSE), (middle, visible)]:
                paragraph = {"unicode": PROSE, "origin": {"DocumentText": {
                    "debug_id": "p", "layout_id": 1, "raw_layout_label": "plain text"}},
                    "content": [{"TranslatedText": {"value": {"unicode": text}}}]}
                path.write_bytes(zstandard.compress(json.dumps({"pages": [{"paragraphs": [paragraph]}]}).encode()))
            stats = dict(checked=0, repaired=0, remaining=0, attempts=0, autoRepair=False)
            if expected_remaining:
                with self.assertRaises(worker.IncompleteTranslationError) as caught:
                    worker.check_capture_quality(before, middle, stats, job, threading.Event())
                self.assertEqual(worker.safe_job_error(caught.exception, "translation")["code"], "translation_untranslated")
            else:
                worker.check_capture_quality(before, middle, stats, job, threading.Event())
            report = (job / "translation-quality.json").read_text(encoding="utf-8")
            self.assertNotIn(PROSE, report)
            self.assertEqual(json.loads(report)["remaining"], expected_remaining)
            self.assertEqual(stats["attempts"], 0)
            self.assertEqual(stats["checked"], 1)

    def test_untranslated_prose_is_only_reported_without_extra_requests(self):
        self.check(PROSE, 1)

    def test_missing_translation_is_reported_without_extra_requests(self):
        self.check("", 1)

    def test_translated_paragraph_does_not_become_a_false_failure(self):
        self.check("实验分析测量结果，并与已有研究进行比较。", 0)

    def test_cancel_does_not_start_a_check(self):
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder)
            (job / "cancel").touch()
            with self.assertRaises(asyncio.CancelledError):
                worker.check_capture_quality(None, None, {}, job, threading.Event())
            self.assertFalse((job / "translation-quality.json").exists())

if __name__ == "__main__": unittest.main()
