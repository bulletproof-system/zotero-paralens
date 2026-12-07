"""Partial worker results: synthetic PDFs and mocked providers, never network."""
import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker


class PartialWorkerTests(unittest.TestCase):
    def run_scenario(self, scenario, auto_repair=True):
        import pymupdf
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.pdf"
            job = root / "job"
            job.mkdir()
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((50, 60), "Synthetic original paragraph")
                pdf.save(source)
            calls = []
            APIError = type("AuthenticationError", (Exception,), {})

            class Layout:
                @classmethod
                def load_onnx(cls): return cls()

            class Config:
                def __init__(self, **kwargs):
                    self.__dict__.update(kwargs)
                    self.report_interval = 0.1
                def cancel_translation(self): pass

            class Translator:
                def __init__(self, *args, **kwargs):
                    self.client = types.SimpleNamespace(chat=types.SimpleNamespace(
                        completions=types.SimpleNamespace(create=lambda **kwargs: None)))
                def llm_translate(self, text, **kwargs): return self.translate(text)
                def translate(self, text):
                    calls.append(text)
                    if text == "fail":
                        raise APIError("PRIVATE_KEY PRIVATE_DOCUMENT")
                    return "Synthetic translated paragraph"

            class Monitor:
                def __init__(self, stages, **kwargs):
                    self.__dict__.update(kwargs)
                def __enter__(self): return self
                def __exit__(self, *_): pass

            def check(before, middle, stats, active_job, cancel):
                self.assertEqual(auto_repair, stats["autoRepair"])
                if scenario == "quality":
                    raise worker.IncompleteTranslationError("PRIVATE_DOCUMENT", quality={
                        "pending": 2, "repaired": 0, "remaining": 2})
                if scenario == "cancel":
                    (active_job / "cancel").touch()
                    raise asyncio.CancelledError()
                if scenario == "internal":
                    raise ValueError("PRIVATE_DOCUMENT")

            def translate(monitor, config):
                if scenario != "all_failed":
                    config.translator.translate("first")
                if scenario in ("initial_api", "repair_api", "all_failed"):
                    try: config.translator.translate("fail")
                    except APIError: pass
                self.assertFalse(monitor.cancel_event.is_set())
                output = config.output_dir / "generated.pdf"
                with pymupdf.open() as pdf:
                    pdf.new_page().insert_text((50, 60), "Synthetic retained translation")
                    pdf.save(output)
                monitor.progress_change_callback(type="progress_update", overall_progress=90)
                return types.SimpleNamespace(mono_pdf_path=output)

            modules = {
                "babeldoc.docvision.base_doclayout": types.SimpleNamespace(DocLayoutModel=Layout),
                "babeldoc.format.pdf.high_level": types.SimpleNamespace(
                    do_translate=translate, get_translation_stage=lambda config: [], safe_save=lambda doc, target: doc.save(target), fix_cmap=lambda *args: None, add_metadata=lambda *args: None),
                "babeldoc.progress_monitor": types.SimpleNamespace(ProgressMonitor=Monitor),
                "babeldoc.format.pdf.translation_config": types.SimpleNamespace(
                    TranslationConfig=Config, WatermarkOutputMode=types.SimpleNamespace(NoWatermark=0)),
                "babeldoc.translator.translator": types.SimpleNamespace(
                    OpenAITranslator=Translator, set_translate_rate_limiter=lambda qps: None),
            }
            data = {"apiKey": "PRIVATE_KEY", "baseURL": "https://example.invalid/v1",
                    "model": "test-only", "sourceLanguage": "en", "targetLanguage": "zh"}
            if auto_repair:
                data["autoRepair"] = True
            with patch.dict(sys.modules, modules), \
                 patch.object(worker, "check_capture_quality", side_effect=check) as check_mock, \
                 patch.object(worker, "make_mapping", side_effect=worker.MappingUnavailableError("PRIVATE_DOCUMENT")):
                if scenario in ("cancel", "all_failed"):
                    expected = {"cancel": asyncio.CancelledError,
                                "all_failed": worker.ProviderJobError}[scenario]
                    with self.assertRaises(expected):
                        asyncio.run(worker.run(data, source, job))
                    self.assertFalse((job / "result.json").exists())
                else:
                    asyncio.run(worker.run(data, source, job))
                    result = json.loads((job / "result.json").read_text())
                    with pymupdf.open(job / "translated.pdf") as pdf:
                        self.assertEqual(len(pdf), 1)
                    if scenario == "success":
                        self.assertNotIn("completion", result)
                        self.assertFalse((job / "artifact-retention.json").exists())
                    else:
                        self.assertEqual(result["completion"], "partial")
                        code = ("translation_untranslated" if scenario == "quality" else
                                "translation_quality_failed" if scenario == "internal" else "api_auth")
                        self.assertEqual(result["warning"]["code"], code)
                        self.assertNotIn("PRIVATE", json.dumps(result))
                        self.assertTrue((job / "partial-warning.json").exists())
                self.assertEqual(check_mock.call_count, int(scenario not in ("initial_api", "all_failed", "repair_api")))
                retained = scenario != "success"
                self.assertEqual((job / "artifact-retention.json").exists(), retained)
                self.assertEqual(any(p.name.startswith("output-") for p in job.iterdir()), retained)
                self.assertEqual(any(p.name.startswith("babeldoc-") for p in job.iterdir()), retained)
                self.assertEqual(calls, ["fail"] if scenario == "all_failed" else
                                 ["first", "fail"] if scenario in ("initial_api", "repair_api") else ["first"])

    def test_partial_quality_and_provider_failures_still_render_pdf(self):
        for scenario in ("quality", "initial_api", "repair_api", "success"):
            with self.subTest(scenario=scenario): self.run_scenario(scenario)

    def test_cancel_and_total_api_failure_are_not_published(self):
        for scenario in ("cancel", "all_failed"):
            with self.subTest(scenario=scenario): self.run_scenario(scenario)

    def test_check_only_default_and_opt_in_internal_errors_keep_pdf(self):
        for auto_repair in (False, True):
            for scenario in ("quality", "internal", "success", "cancel"):
                with self.subTest(auto_repair=auto_repair, scenario=scenario):
                    self.run_scenario(scenario, auto_repair=auto_repair)


if __name__ == "__main__": unittest.main()
