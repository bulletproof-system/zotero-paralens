"""Bounded repair regressions: synthetic paragraphs, local/mock API only."""
import asyncio
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker

PROSE = "The experiment analyzes the measured results and compares the values with previous reports from other researchers."
CHINESE = "实验分析测量结果，并与已有研究进行比较。"


def response(content):
    return types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content=content), finish_reason="stop")])


class RepairTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.job = Path(folder.name)
        self.stats = {"repaired": 0, "attempts": 0}
        self.cancel = threading.Event()
        self.calls = []

    def provider(self, responses):
        def translate(prompt, **kwargs):
            self.calls.append(prompt)
            result = next(responses)
            if isinstance(result, Exception): raise result
            if callable(result): return result()
            return result
        translator = types.SimpleNamespace(llm_translate=translate)
        worker.install_paragraph_repair(translator, self.job, self.cancel, self.stats)
        return translator.llm_translate

    def test_english_echo_retries_once_then_commits_single_fallback(self):
        translate = self.provider(iter([PROSE, PROSE, CHINESE]))
        self.assertEqual(translate("role\nNow translate the following text:\n\n" + PROSE), CHINESE)
        self.assertEqual(self.stats, {"repaired": 1, "attempts": 2})
        self.assertIn("previous repair was incomplete", self.calls[-1])

    def test_batch_repairs_only_pending_ids_and_preserves_formula_and_style(self):
        source = "<style id='2'>" + PROSE + "</style>{v1}"
        prompt = "role\n## Here is the input:\n\n" + json.dumps([
            dict(id=0, input=source, layout_label="text"), dict(id=1, input=PROSE, layout_label="title")])
        good = "<style id='2'>" + CHINESE + "</style>{v1}"
        outputs = [dict(id=1, output=CHINESE), dict(id=0, output=source)]
        translate = self.provider(iter([json.dumps(outputs), CHINESE, good]))
        self.assertEqual(json.loads(translate(prompt)), [outputs[0], dict(id=0, output=good)])
        self.assertEqual(self.stats, {"repaired": 1, "attempts": 2})
        self.assertIn(source, self.calls[-1])

    def test_ambiguous_batch_ids_cannot_trigger_repairs(self):
        rows = [dict(id=i, input=PROSE, layout_label="text") for i in (0, 1)]
        prompt = "role\n## Here is the input:\n\n" + json.dumps(rows)
        reply = json.dumps([dict(id=0, output=PROSE)] * 2)
        self.assertEqual(self.provider(iter([reply]))(prompt), reply)
        self.assertEqual(len(self.calls), 1)

    def test_rejected_repairs_preserve_previous_usable_reply(self):
        source = PROSE + "{v1}"
        previous = CHINESE + source
        translate = self.provider(iter([previous, CHINESE, CHINESE + "{v2}"]))
        self.assertEqual(translate("role\nNow translate the following text:\n\n" + source), previous)
        self.assertEqual(self.stats, {"repaired": 0, "attempts": 2})

    def test_cancel_during_repair_discards_reply_and_stops_new_requests(self):
        def cancel():
            self.cancel.set()
            return CHINESE
        translate = self.provider(iter([PROSE, cancel]))
        with self.assertRaises(asyncio.CancelledError):
            translate("role\nNow translate the following text:\n\n" + PROSE)
        self.assertEqual(self.stats, {"repaired": 0, "attempts": 1})

    def test_empty_repair_is_bounded_and_a_recovered_reply_is_used(self):
        translate = self.provider(iter([PROSE, worker.IncompleteTranslationError("empty"), CHINESE]))
        self.assertEqual(translate("role\nNow translate the following text:\n\n" + PROSE), CHINESE)
        self.assertEqual(self.stats, {"repaired": 1, "attempts": 2})

    def test_failed_repair_keeps_the_initial_reply(self):
        translate = self.provider(iter([PROSE, worker.ProviderJobError({"code": "api_auth"})]))
        self.assertEqual(translate("role\nNow translate the following text:\n\n" + PROSE), PROSE)
        self.assertEqual(self.stats, {"repaired": 0, "attempts": 1})

    def test_real_sdk_repair_rate_limit_and_server_errors_do_not_retry(self):
        import httpx
        import openai
        from babeldoc.translator.translator import OpenAITranslator
        # Invoke the pinned 100-attempt decorated method, but all HTTP goes
        # through MockTransport. No real endpoint, key, model or disk cache.
        for status in (429, 500):
            with self.subTest(status=status):
                calls = []
                def handle(request):
                    calls.append(request)
                    return httpx.Response(status, json={"error": {"message": "PRIVATE_MESSAGE", "type": "synthetic"}})
                with httpx.Client(transport=httpx.MockTransport(handle)) as http:
                    client = openai.OpenAI(api_key="synthetic", base_url="https://example.invalid/v1", http_client=http)
                    translator = types.SimpleNamespace(
                        client=client, send_temperature=False, enable_json_mode_if_requested=False,
                        send_dashscope_header=False, extra_body={}, model="test-only")
                    worker.guard_api_response(translator, threading.Event(), {"concurrency": 1, "qps": 10})
                    expected = worker.ProviderJobError if status == 429 else openai.InternalServerError
                    with worker.repair_api_scope(0), self.assertRaises(expected) as caught:
                        OpenAITranslator.do_llm_translate(translator, "Synthetic prompt", rate_limit_params={})
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0].extensions["timeout"]["read"], 60)
                    self.assertEqual(client.max_retries, 0)
                    if status == 429:
                        self.assertEqual(worker.safe_job_error(caught.exception, "translation")["code"], "api_rate_limit")
                        self.assertNotIn("PRIVATE", str(caught.exception))

    def test_repair_scope_is_thread_local_and_restored_on_failure(self):
        calls = []
        def create(**options):
            calls.append(options)
            return response(CHINESE)
        translator = types.SimpleNamespace(client=types.SimpleNamespace(
            chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
        worker.guard_api_response(translator, threading.Event())
        def call(): translator.client.chat.completions.create(max_tokens=2048)
        with self.assertRaises(RuntimeError):
            with worker.repair_api_scope(1):
                thread = threading.Thread(target=call)
                thread.start()
                thread.join()
                call()
                raise RuntimeError("synthetic")
        call()
        self.assertEqual([c["max_tokens"] for c in calls], [8192, 16384, 8192])
        self.assertNotIn("timeout", calls[0])
        self.assertEqual(calls[1]["timeout"], 60)
        self.assertNotIn("timeout", calls[2])


if __name__ == "__main__": unittest.main()
