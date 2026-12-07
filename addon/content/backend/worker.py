"""Single-job BabelDOC v0.8.1 worker. Run via uv in backend/.venv.

The config path is the sole CLI argument. No API credentials in argv/status/logs.
"""
import asyncio
import json
from importlib.metadata import version
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from mapping_adapter import make_mapping, unavailable_mapping, MappingUnavailableError, _snapshot


_atomic_write_lock = threading.Lock()
_diagnostic_lock = threading.Lock()


def atomic_json(path, value):
    # Serialize callbacks within one worker; distinct temp names also protect
    # independent writers. Native Windows renames to the same destination are
    # not reliably concurrent even when each source has a different name.
    with _atomic_write_lock:
        _atomic_json(path, value)


def _atomic_json(path, value):
    path = Path(path)
    if path.name == "progress.json" and isinstance(value, dict):
        value = dict(value)
        percent = value.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)) or not math.isfinite(percent):
            percent = 0
        try:
            previous = json.loads(path.read_text(encoding="utf-8")).get("percent", 0)
        except (OSError, ValueError, AttributeError):
            previous = 0
        if isinstance(previous, bool) or not isinstance(previous, (int, float)) or not math.isfinite(previous):
            previous = 0
        value["percent"] = max(0, min(97, max(percent, previous)))
        for name in ("completed", "total"):
            if name in value and (type(value[name]) is not int or value[name] < 0):
                value.pop(name)
        if "completed" in value and "total" in value:
            value["completed"] = min(value["completed"], value["total"])
    # Progress callbacks can come from two BabelDOC executor pools. A shared
    # name.tmp races (one thread renames/deletes another's pending write),
    # turning a long job into intermittent FileNotFound/Permission errors.
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    temp = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
        for attempt in range(6):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                # Windows readers/antivirus can briefly deny replacement.
                # A persistent permissions/disk problem must still fail safely.
                if attempt == 5:
                    raise
                time.sleep(0.01 * (2 ** attempt))
    finally:
        temp.unlink(missing_ok=True)


def performance_options(data):
    result = {}
    for name, default, maximum in (("concurrency", 4, 16), ("qps", 2, 10)):
        value = data.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise ValueError("Invalid translation performance option")
        result[name] = value
    return result


def load_config(path):
    path = Path(path).resolve(strict=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    finally:
        path.unlink(missing_ok=True)
    if not isinstance(data, dict):
        raise ValueError("Invalid job configuration")
    source = Path(data["sourcePath"]).resolve(strict=True)
    job = Path(data["jobDirectory"]).resolve(strict=True)
    if not source.is_file() or source.suffix.lower() != ".pdf":
        raise ValueError("Source must be an existing PDF")
    if not job.is_dir() or job == source.parent or source.is_relative_to(job):
        raise ValueError("Job directory must be separate from the source PDF")
    with source.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError("Source does not have a PDF header")
    for name in ("apiKey", "model", "baseURL", "sourceLanguage", "targetLanguage"):
        if not isinstance(data.get(name), str) or not data[name].strip():
            raise ValueError(f"Missing job field: {name}")
    # The caller has already verified HTTPS/loopback URL; verify again at worker boundary.
    from urllib.parse import urlsplit
    url = urlsplit(data["baseURL"])
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("Remote translation API must use HTTPS")
    if url.username or url.password or url.query or url.fragment:
        raise ValueError("API URL must not contain credentials")
    if type(data.get("autoRepair", False)) is not bool:
        raise ValueError("Invalid automatic repair option")
    data.update(performance_options(data))
    return data, source, job


def configure_provider_client(translator, data):
    """Attach OpenCode attribution only to its official Chat Completions bases.

    The required x-opencode-session stays fixed for every request in one job,
    including retries and optional repair. IDs contain no profile/PDF paths.
    Keep these as SDK defaults: BabelDOC passes its own extra_headers per call.
    """
    from urllib.parse import urlsplit
    url = urlsplit(data["baseURL"])
    if (url.scheme != "https" or url.hostname != "opencode.ai"
            or url.port not in (None, 443) or url.username or url.password
            or url.query or url.fragment
            or url.path.rstrip("/") not in ("/zen/v1", "/zen/go/v1")):
        return False
    session = "ses_" + uuid.uuid4().hex + uuid.uuid4().hex
    plugin_version = data.get("pluginVersion", "unknown")
    if not isinstance(plugin_version, str) or not re.fullmatch(r"[A-Za-z0-9.+-]{1,40}", plugin_version):
        plugin_version = "unknown"
    translator.client = translator.client.with_options(default_headers={
        "x-opencode-session": session,
        "x-opencode-session-id": session,
        "x-opencode-client": "paralens",
        "User-Agent": "ParaLens/" + plugin_version,
    })
    return True


def runtime_diagnostics():
    result = {"python": ".".join(map(str, sys.version_info[:3]))}
    for name in ("babeldoc", "pymupdf", "openai", "httpx", "onnxruntime"):
        try:
            value = version(name)
            result[name] = value if re.fullmatch(r"[A-Za-z0-9.+-]{1,40}", value) else "unknown"
        except Exception:
            result[name] = "unavailable"
    return result


def diagnostic_stage(diagnostics, stage, backend=False):
    now = time.monotonic()
    with _diagnostic_lock:
        if backend:
            diagnostics["backendStage"] = stage
        else:
            diagnostics["stage"] = stage
        if diagnostics.get("_lastStage") == stage:
            return
        previous = diagnostics.get("_lastStage")
        if previous is not None:
            timings = diagnostics.setdefault("stageDurationsMs", {})
            timings[previous] = timings.get(previous, 0) + round((now - diagnostics["_stageStarted"]) * 1000)
        diagnostics["_lastStage"] = stage
        diagnostics["_stageStarted"] = now
    if "_job" in diagnostics:
        write_job_diagnostics(diagnostics["_job"], diagnostics)


def write_job_diagnostics(job, diagnostics, final=False):
    """Only known fields and numerical metadata; no config, paths or API output."""
    now = time.monotonic()
    with _diagnostic_lock:
        if not final and now - diagnostics.get("_lastWritten", 0) < 2:
            return
        diagnostics["_lastWritten"] = now
        detail = {"schemaVersion": 1, "stage": diagnostics.get("stage", "backend_load"),
                  "elapsedMs": round((now - diagnostics.get("_started", now)) * 1000),
                  "runtime": diagnostics.get("runtime", {}),
                  "stageDurationsMs": dict(diagnostics.get("stageDurationsMs", {}))}
        if diagnostics.get("_lastStage") is not None:
            stage = diagnostics["_lastStage"]
            detail["stageDurationsMs"][stage] = detail["stageDurationsMs"].get(stage, 0) + round((now - diagnostics["_stageStarted"]) * 1000)
        for name in ("backendStage", "operation", "artifactsRetained", "cleanupPending"):
            if name in diagnostics:
                detail[name] = diagnostics[name]
        # Each nested object is filtered too, even if a caller attaches extra data.
        for name, fields in {
            "api": ("requests", "successful", "failed", "retries", "emptyResponses", "truncatedResponses",
                    "promptTokens", "completionTokens", "totalTokens", "requestDurationMs", "activeRequests", "peakActiveRequests"),
            "input": ("bytes", "pages", "pathLength", "filenameLength"),
            "pdfSave": ("attempts", "successful", "failed", "maxPathLength", "lastPathLength"),
            "mapping": ("segments", "aligned", "uncertain", "sourceMissing", "targetMissing", "unchanged"),
        }.items():
            values = diagnostics.get(name)
            if isinstance(values, dict):
                detail[name] = {field: values[field] for field in fields
                                if type(values.get(field)) is int and values[field] >= 0}
                if name == "api":
                    statuses = values.get("httpStatuses", {})
                    if isinstance(statuses, dict):
                        detail[name]["httpStatuses"] = {key: count for key, count in statuses.items()
                            if isinstance(key, str) and re.fullmatch(r"[1-5][0-9]{2}", key)
                            and type(count) is int and count >= 0}
                if name == "input":
                    detail[name].update({field: values[field] for field in ("encrypted", "repaired")
                                        if type(values.get(field)) is bool})
    try:
        atomic_json(Path(job) / "diagnostics.json", detail)
    except (OSError, ValueError):
        pass  # Diagnostics cannot hide a translation or storage error.


def translation_progress(event, translation_end=None):
    overall = event.get("overall_progress", 0)
    if not isinstance(overall, (int, float)) or not math.isfinite(overall):
        overall = 0
    percent = max(0, min(90, overall * 0.9))
    if translation_end is not None and 0 < translation_end < 100:
        # The native progress monitor switches from translation to typesetting here.
        percent = (75 * min(overall, translation_end) / translation_end
                   if overall <= translation_end else
                   80 + 10 * min(overall - translation_end, 100 - translation_end) / (100 - translation_end))
    return {
        "stage": str(event.get("stage", ""))[:120],
        "completed": event.get("stage_current", 0), "total": event.get("stage_total", 0),
        "percent": percent,
    }


@contextmanager
def watch_cancellation(job, cancellation, diagnostics=None):
    """Cancellation must work during long provider calls, not just UI progress ticks."""
    stop = threading.Event()
    def watch():
        while not stop.wait(0.2):
            if (job / "cancel").exists():
                cancellation.set()
                return
            if diagnostics is not None:
                write_job_diagnostics(job, diagnostics)
    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def guard_translator(translator, job, cancellation):
    # BabelDOC's paragraph translator catches provider exceptions and can
    # publish an untranslated PDF as success. Keep only safe classifications
    # outside its fallback path, and do not start more requests after cancel.
    state = {"successful": 0, "failed": 0, "error": None}
    lock = threading.Lock()
    for name in ("translate", "llm_translate"):
        original = getattr(translator, name, None)
        if original is None:
            continue
        def guarded(*args, _original=original, **kwargs):
            if cancellation.is_set() or (job / "cancel").exists():
                cancellation.set()
                raise asyncio.CancelledError()
            try:
                result = _original(*args, **kwargs)
            except Exception as error:
                status = safe_job_error(error, "translation")
                if (isinstance(error, IncompleteTranslationError)
                        and getattr(_repair_request, "attempt", None) is not None):
                    # The bounded repair loop owns this recoverable response.
                    # A later valid repair must not leave a stale API failure.
                    raise
                with lock:
                    state["failed"] += 1
                    if not state["error"] or state["error"]["code"] != "api_auth":
                        state["error"] = status
                # Invalid credentials cannot become valid by retrying every
                # paragraph; prevent hundreds of further billable requests.
                if status["code"] == "api_auth":
                    cancellation.set()
                raise
            with lock:
                state["successful"] += 1
            return result
        setattr(translator, name, guarded)
    return state


class ProviderJobError(RuntimeError):
    def __init__(self, status):
        super().__init__("Provider translation failed")
        self.safe_status = status


class IncompleteTranslationError(RuntimeError):
    """Never include provider output or PDF prose in the exception message."""
    def __init__(self, message, quality=None):
        super().__init__(message)
        self.quality = quality


REPAIR_ATTEMPTS = 2
REPAIR_TIMEOUT_SECONDS = 60
_repair_request = threading.local()


@contextmanager
def repair_api_scope(attempt):
    """Bound only this thread's repair requests; never alter other API pools."""
    previous = getattr(_repair_request, "attempt", None)
    _repair_request.attempt = attempt
    try:
        yield
    finally:
        _repair_request.attempt = previous


def translation_api_options(options):
    """Avoid implicit high-effort thinking in known dual-mode DeepSeek models.

    BabelDOC consumes content, not reasoning_content. Do not send a provider-
    specific option to unrelated models or override an explicit thinking mode.
    See api-docs.deepseek.com/guides/thinking_mode/.
    """
    result = dict(options)
    if result.get("model") in {"deepseek-flash", "deepseek-v4-pro", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"}:
        body = dict(result.get("extra_body") or {})
        body.setdefault("thinking", {"type": "disabled"})
        result["extra_body"] = body
    return result


class RequestGate:
    """One job-wide bound shared by both BabelDOC pools and every retry.

    Use monotonic time and cancellation-aware waits; waiting requests hold no
    API slot and cancelled waiters never dispatch new billable requests.
    """
    def __init__(self, concurrency, qps, cancellation):
        self.concurrency = concurrency
        self.interval = 1.0 / qps
        self.cancellation = cancellation
        self.condition = threading.Condition()
        self.active = 0
        self.next_start = 0.0

    @contextmanager
    def request(self):
        with self.condition:
            while True:
                if self.cancellation.is_set():
                    raise asyncio.CancelledError()
                now = time.monotonic()
                if self.active < self.concurrency and now >= self.next_start:
                    self.active += 1
                    self.next_start = now + self.interval
                    break
                self.condition.wait(timeout=0.05)
        try:
            if self.cancellation.is_set():
                raise asyncio.CancelledError()
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()


def guard_api_response(translator, cancellation, performance=None, diagnostics=None):
    create = translator.client.chat.completions.create
    metrics = None
    if diagnostics is not None:
        metrics = diagnostics.setdefault("api", {"requests": 0, "successful": 0, "failed": 0,
            "retries": 0, "emptyResponses": 0, "truncatedResponses": 0,
            "promptTokens": 0, "completionTokens": 0, "totalTokens": 0,
            "requestDurationMs": 0, "activeRequests": 0, "peakActiveRequests": 0,
            "httpStatuses": {}})

    def invoke(*args, **options):
        started = time.monotonic()
        if metrics is not None:
            with _diagnostic_lock:
                metrics["requests"] += 1
                metrics["activeRequests"] += 1
                metrics["peakActiveRequests"] = max(metrics["peakActiveRequests"], metrics["activeRequests"])
        try:
            response = create(*args, **options)
        except Exception as error:
            if metrics is not None:
                with _diagnostic_lock:
                    metrics["failed"] += 1
                    status = getattr(error, "status_code", None)
                    if type(status) is int and 100 <= status <= 599:
                        statuses = metrics["httpStatuses"]
                        statuses[str(status)] = statuses.get(str(status), 0) + 1
            raise
        else:
            if metrics is not None:
                with _diagnostic_lock:
                    metrics["successful"] += 1
                    for attribute, field in (("prompt_tokens", "promptTokens"), ("completion_tokens", "completionTokens"), ("total_tokens", "totalTokens")):
                        count = getattr(getattr(response, "usage", None), attribute, None)
                        if type(count) is int and count >= 0:
                            metrics[field] += count
                    statuses = metrics["httpStatuses"]
                    statuses["200"] = statuses.get("200", 0) + 1
            return response
        finally:
            if metrics is not None:
                with _diagnostic_lock:
                    metrics["activeRequests"] -= 1
                    metrics["requestDurationMs"] += round((time.monotonic() - started) * 1000)
                if "_job" in diagnostics:
                    write_job_diagnostics(diagnostics["_job"], diagnostics)

    gate = RequestGate(performance["concurrency"], performance["qps"], cancellation) if performance else None
    # SDK-internal retries bypass create(). Replace connection/server retries
    # below; BabelDOC retains its own 429 backoff. Every attempt uses our gate.
    if gate:
        translator.client.max_retries = 0
    def request(*args, **options):
        attempts = 1 if getattr(_repair_request, "attempt", None) is not None else 3
        for attempt in range(attempts):
            try:
                if gate:
                    with gate.request():
                        return invoke(*args, **options)
                return invoke(*args, **options)
            except Exception as error:
                if not gate or attempt == attempts - 1:
                    raise
                import openai
                status = getattr(error, "status_code", None)
                retryable = (isinstance(error, openai.APIConnectionError)
                             or isinstance(status, int) and (status in (408, 409) or status >= 500))
                if not retryable:
                    raise  # 401/403 never retry; 429 belongs to BabelDOC.
                if metrics is not None:
                    with _diagnostic_lock:
                        metrics["retries"] += 1
                if cancellation.wait(0.5 * (2 ** attempt)):
                    raise asyncio.CancelledError() from None

    def complete(*args, **kwargs):
        kwargs = translation_api_options(kwargs)
        # BabelDOC 0.8.1 caps LLM requests at 2048 tokens. Reasoning gateways
        # may consume that budget before emitting content. Retry once with a
        # larger budget; empty/truncated output must never become original prose.
        requested = kwargs.get("max_tokens", 0) or 0
        repair_attempt = getattr(_repair_request, "attempt", None)
        if repair_attempt is not None:
            # Paragraph retries belong to the worker, without nested SDK,
            # transport, budget and BabelDOC retry loops. One request per try.
            translator.client.max_retries = 0
            kwargs["timeout"] = REPAIR_TIMEOUT_SECONDS
            budgets = (max(8192 if repair_attempt == 0 else 16384, requested),)
        else:
            budgets = (max(8192, requested), max(16384, requested))
        for budget_index, budget in enumerate(budgets):
            if budget_index and metrics is not None:
                with _diagnostic_lock:
                    metrics["retries"] += 1
            if cancellation.is_set():
                raise asyncio.CancelledError()
            options = dict(kwargs, max_tokens=budget)
            try:
                response = request(*args, **options)
            except Exception as error:
                if repair_attempt is not None:
                    status = safe_job_error(error, "translation")
                    if status["code"] == "api_rate_limit":
                        # Pinned BabelDOC retries RateLimitError up to 100
                        # times. A repair must instead stop and retain the PDF.
                        raise ProviderJobError(status) from None
                raise
            choices = getattr(response, "choices", None)
            choice = choices[0] if choices else None
            content = getattr(getattr(choice, "message", None), "content", None)
            finish = getattr(choice, "finish_reason", None)
            if metrics is not None:
                with _diagnostic_lock:
                    if not isinstance(content, str) or not content.strip():
                        metrics["emptyResponses"] += 1
                    if finish == "length":
                        metrics["truncatedResponses"] += 1
            if isinstance(content, str) and content.strip() and finish not in ("length", "content_filter"):
                return response
            if finish == "content_filter":
                break
        raise IncompleteTranslationError("API returned empty or truncated translation")
    translator.client.chat.completions.create = complete


def _english_prose(text):
    return len(re.findall(r"[A-Za-z]{3,}", text or "")) >= 12 and len(re.findall(r"[A-Za-z]", text or "")) >= 80


def _bibliography_entries(text):
    matches = list(re.finditer(r"\[(\d{1,3})\]", text or ""))
    if len(matches) < 3 or len(re.findall(r"\b(?:19|20)\d{2}\b", text or "")) < 3:
        return None
    prefix = (text or "")[:matches[0].start()]
    if _english_prose(prefix):
        return None  # Normal prose with inline citations is not a bibliography.
    # A short venue/URL continuation from the previous page is permitted;
    # it is below the prose threshold, not a blanket cross-page exemption.
    indices = [int(match.group(1)) for match in matches]
    if indices != sorted(set(indices)):
        return None
    return {int(match.group(1)): (text or "")[match.end():matches[i+1].start() if i+1 < len(matches) else None]
            for i, match in enumerate(matches)}


def _untranslated_prose(text, source=None):
    # Bibliographic authors, venues and identifiers stay in their original
    # spelling. This is NOT a blanket references exemption: every substantial
    # numbered source entry must still have a Chinese title/description, and
    # real English prose inside a partially translated entry still fails.
    entries = _bibliography_entries(source) if source else None
    if entries:
        matches = list(re.finditer(r"\[(\d{1,3})\]", text or ""))
        indices = [int(match.group(1)) for match in matches]
        if indices != list(entries):
            return True
        clauses = {"is", "are", "was", "were", "have", "has", "had", "can", "could", "will", "would",
                   "should", "must", "we", "our", "this", "these", "they", "that", "which",
                   "shows", "show", "demonstrates", "proposes", "enables", "analyzes", "compares",
                   "reports", "predicts", "produces", "achieves", "uses", "presents", "provides",
                   "introduces", "evaluates", "improves", "reduces", "increases"}
        for i, match in enumerate(matches):
            entry = (text or "")[match.end():matches[i+1].start() if i+1 < len(matches) else None]
            original = entries[int(match.group(1))]
            if _english_prose(original) and not re.search(r"[\u3400-\u9fff]", entry):
                return True
            for part in re.split(r"[\u3400-\u9fff]+", entry):
                words = {word.lower() for word in re.findall(r"[A-Za-z]+", part)}
                if _english_prose(part) and words & clauses:
                    return True
        return False
    # Chinese elsewhere must not hide an untranslated English passage.
    return any(_english_prose(part) for part in re.split(r"[\u3400-\u9fff]+", text or ""))


QUALITY_LABELS = {"text", "plain text", "figure_caption", "table_caption", "title", "paragraph_title"}


def install_paragraph_repair(translator, job, cancellation, stats):
    """Repair prepared provider text before Rust restores formulas and styles."""
    original = translator.llm_translate
    lock = threading.Lock()
    tokens = re.compile(r"\{v\d+\}|<style id=['\"]\d+['\"]>|</style>")

    def repair(source, previous):
        if not _english_prose(source) or (previous.strip() and not _untranslated_prose(previous, source)):
            return previous
        for attempt in range(REPAIR_ATTEMPTS):
            if cancellation.is_set() or (job / "cancel").exists():
                raise asyncio.CancelledError()
            with lock:
                stats["attempts"] += 1
            atomic_json(job / "progress.json", {"stage": f"补译疑似漏译段落（第 {attempt + 1} 次尝试）"})
            instruction = "Translate every sentence into Simplified Chinese. Preserve all formula placeholders and style tags verbatim and return only the translation."
            if attempt:
                instruction += " The previous repair was incomplete."
            try:
                with repair_api_scope(attempt):
                    candidate = original(instruction + "\n\n" + source, rate_limit_params={})
            except IncompleteTranslationError:
                continue
            except Exception:
                # The provider guard records the failure. Keep the usable initial reply.
                return previous
            if cancellation.is_set() or (job / "cancel").exists():
                raise asyncio.CancelledError()
            if (isinstance(candidate, str) and re.search(r"[\u3400-\u9fff]", candidate)
                    and tokens.findall(candidate) == tokens.findall(source)
                    and not _untranslated_prose(candidate, source)):
                with lock:
                    stats["repaired"] += 1
                return candidate
        return previous

    def checked(prompt, *args, **kwargs):
        reply = original(prompt, *args, **kwargs)
        if not isinstance(prompt, str) or not isinstance(reply, str):
            return reply
        # BabelDOC's batch and single-paragraph fallback have distinct output formats.
        marker = "\n## Here is the input:\n\n"
        if marker in prompt:
            try:
                rows = json.loads(prompt.split(marker, 1)[1])
                outputs = json.loads(reply)
                if not isinstance(rows, list) or not isinstance(outputs, list) or len(rows) != len(outputs):
                    return reply
                sources = {row["id"]: row for row in rows}
                ids = [row["id"] for row in outputs]
                if (len(set(ids)) != len(ids) or set(ids) != sources.keys()
                        or any(not isinstance(row.get("output"), str) for row in outputs)):
                    return reply
            except (KeyError, ValueError, TypeError, AttributeError):
                return reply  # Rust owns validation and fallback for malformed batches.
            for row in outputs:
                source = sources[row["id"]]
                if source.get("layout_label") in QUALITY_LABELS and isinstance(source.get("input"), str):
                    row["output"] = repair(source["input"], row["output"])
            return json.dumps(outputs, ensure_ascii=False)
        marker = "\nNow translate the following text:\n\n"
        if marker in prompt:
            return repair(prompt.split(marker, 1)[1], reply)
        return reply
    translator.llm_translate = checked


def check_capture_quality(before, middle, stats, job, cancellation):
    if cancellation.is_set() or (job / "cancel").exists():
        raise asyncio.CancelledError()
    originals = _snapshot(before)["page"]
    translated = _snapshot(middle)["page"]
    for index, page in enumerate(originals):
        if cancellation.is_set() or (job / "cancel").exists():
            raise asyncio.CancelledError()
        by_id = {}
        if index < len(translated):
            for output in translated[index]["pdf_paragraph"]:
                key = output["debug_id"]
                by_id[key] = "" if key in by_id else output["_rendered_text"]
        for paragraph in page["pdf_paragraph"]:
            text = paragraph["unicode"]
            if paragraph["layout_label"] not in QUALITY_LABELS or not paragraph["debug_id"] or not _english_prose(text):
                continue
            stats["checked"] += 1
            output = by_id.get(paragraph["debug_id"]) or ""
            if not output.strip() or _untranslated_prose(output, text):
                stats["remaining"] += 1
    stats["pending"] = stats["remaining"] + stats["repaired"]
    atomic_json(job / "translation-quality.json", stats)
    if stats["remaining"]:
        raise IncompleteTranslationError("Untranslated paragraphs detected", quality=stats)


def finalize_translation(source, pdf, before, translated_il, after, job, diagnostics=None, warning=None, backend_version=None):
    """Finish a generated translation; shared by live jobs and offline artifact replay.
    No API calls or model loading occur in this postprocessing boundary.
    """
    diagnostics = diagnostics if diagnostics is not None else {}
    def mapping_progress(completed, total):
        if (job / "cancel").exists():
            raise RuntimeError("Translation cancelled")
        atomic_json(job / "progress.json", {
            "stage": "生成段落映射", "completed": completed, "total": total,
            "percent": 90 + (completed / total * 6 if total else 0),
        })

    diagnostic_stage(diagnostics, "mapping")
    try:
        draft = make_mapping(
            source, pdf, before, translated_il, after,
            on_progress=mapping_progress,
        )
    except MappingUnavailableError:
        if (job / "cancel").exists():
            raise RuntimeError("Translation cancelled") from None
        draft = unavailable_mapping(source, pdf)
        atomic_json(job / "mapping-warning.json", {"schemaVersion": 1, "code": "mapping_unavailable"})
    except Exception as error:
        if (job / "cancel").exists():
            raise RuntimeError("Translation cancelled") from None
        # A valid translated PDF is useful even if paragraph mapping failed.
        # Persist only classifications, never raw exception text or credentials.
        warning = warning or safe_job_error(error, "mapping")
        draft = unavailable_mapping(source, pdf)
    if (job / "cancel").exists():
        raise RuntimeError("Translation cancelled")
    if backend_version is not None:
        draft["provenance"]["backendVersion"] = backend_version
    statuses = {}
    reasons = {"sourceMissing": 0, "targetMissing": 0, "unchanged": 0}
    for segment in draft.get("segments", []):
        status = segment.get("status")
        if status in ("aligned", "uncertain", "failed", "skipped"):
            statuses[status] = statuses.get(status, 0) + 1
        if status == "uncertain":
            if not segment.get("source"): reasons["sourceMissing"] += 1
            if not segment.get("target"): reasons["targetMissing"] += 1
            if segment.get("source") and segment.get("target"): reasons["unchanged"] += 1
    diagnostics["mapping"] = {"segments": len(draft.get("segments", [])),
                              "aligned": statuses.get("aligned", 0),
                              "uncertain": statuses.get("uncertain", 0), **reasons}
    diagnostic_stage(diagnostics, "publish")
    published = job / "translated.pdf"
    if published.exists():
        raise RuntimeError("Translation output already exists; use a fresh job directory")
    atomic_json(job / "progress.json", {"stage": "保存翻译结果", "percent": 97})
    shutil.copyfile(pdf, published)
    atomic_json(job / "mapping.v1.json", draft)
    result = {
        "translatedPdfPath": str(published),
        "mappingDraftPath": str(job / "mapping.v1.json"),
    }
    if warning:
        result.update(completion="partial", warning=warning)
        atomic_json(job / "partial-warning.json", warning)
    atomic_json(job / "result.json", result)


async def run(data, source, job, diagnostics=None):
    diagnostics = diagnostics if diagnostics is not None else {}
    diagnostics.update(_started=time.monotonic(), _job=Path(job), runtime=runtime_diagnostics())
    try:
        await _run(data, source, job, diagnostics)
    finally:
        for module, functions in diagnostics.pop("_restoreFunctions", []):
            for name, function in functions.items():
                setattr(module, name, function)
        write_job_diagnostics(job, diagnostics, final=True)


async def _run(data, source, job, diagnostics):
    diagnostics = diagnostics if diagnostics is not None else {}
    performance = performance_options(data)
    auto_repair = data.get("autoRepair") is True
    diagnostic_stage(diagnostics, "backend_load")
    if (job / "cancel").exists():
        raise RuntimeError("Translation cancelled")
    atomic_json(job / "progress.json", {"stage": "加载后端与模型", "percent": 0})
    from babeldoc.docvision.base_doclayout import DocLayoutModel
    from babeldoc.format.pdf.high_level import do_translate, get_translation_stage
    import babeldoc.format.pdf.high_level as high_level
    import pymupdf
    with pymupdf.open(source) as input_pdf:
        diagnostics["input"] = {"bytes": source.stat().st_size, "pages": len(input_pdf),
                                "pathLength": len(str(source)), "filenameLength": len(source.name),
                                "repaired": bool(input_pdf.is_repaired), "encrypted": bool(input_pdf.is_encrypted)}
    saves = diagnostics["pdfSave"] = {"attempts": 0, "successful": 0, "failed": 0, "maxPathLength": 0}
    diagnostics.setdefault("_restoreFunctions", []).append((high_level, {name: getattr(high_level, name) for name in ("safe_save", "fix_cmap", "add_metadata")}))
    original_save = high_level.safe_save
    def diagnosed_save(doc, *args, **kwargs):
        target = args[0] if args else kwargs.get("filename", "")
        path_length = len(str(target))
        saves["attempts"] += 1
        saves["lastPathLength"] = path_length
        saves["maxPathLength"] = max(saves["maxPathLength"], path_length)
        previous_operation = diagnostics.get("operation")
        diagnostics["operation"] = "pdf_save"
        try:
            result = original_save(doc, *args, **kwargs)
        except Exception:
            saves["failed"] += 1
            raise
        else:
            saves["successful"] += 1
            if previous_operation is None: diagnostics.pop("operation", None)
            else: diagnostics["operation"] = previous_operation
            return result
    high_level.safe_save = diagnosed_save
    for function, label in (("fix_cmap", "修复字体字符映射"), ("add_metadata", "写入 PDF 元数据")):
        original = getattr(high_level, function)
        def postprocess(*args, _original=original, _label=label, **kwargs):
            diagnostic_stage(diagnostics, _label, backend=True)
            atomic_json(job / "progress.json", {"stage": _label, "percent": 90})
            return _original(*args, **kwargs)
        setattr(high_level, function, postprocess)
    from babeldoc.progress_monitor import ProgressMonitor
    from babeldoc.format.pdf.translation_config import TranslationConfig, WatermarkOutputMode
    from babeldoc.translator.translator import OpenAITranslator, set_translate_rate_limiter
    working = Path(tempfile.mkdtemp(prefix="babeldoc-", dir=job))
    output = Path(tempfile.mkdtemp(prefix="output-", dir=job))
    try:
        # The programmatic BabelDOC entry point does not apply CLI QPS settings
        # and leaves an upstream limiter at 5. Do not silently cap a configured
        # 6-10 QPS job there; the cancellation-aware API gate is authoritative.
        set_translate_rate_limiter(max(5, performance["qps"]))
        translator = OpenAITranslator(
            data["sourceLanguage"], data["targetLanguage"], data["model"],
            base_url=data["baseURL"], api_key=data["apiKey"],
            # BabelDOC's cache is shared across profiles/providers and does not
            # include base_url. Never reuse a response from a different endpoint.
            ignore_cache=True,
        )
        configure_provider_client(translator, data)
        cancellation = threading.Event()
        # Authentication failures stop provider traffic while native typesetting can finish.
        provider_stop = threading.Event()
        guard_api_response(translator, provider_stop, performance, diagnostics)
        provider_state = guard_translator(translator, job, provider_stop)
        english_to_chinese = data["sourceLanguage"] == "en" and data["targetLanguage"] == "zh"
        quality = {"checked": 0, "pending": 0, "remaining": 0, "attempts": 0, "repaired": 0, "autoRepair": auto_repair}
        if auto_repair and english_to_chinese:
            install_paragraph_repair(translator, job, provider_stop, quality)
        diagnostic_stage(diagnostics, "model_load")
        atomic_json(job / "progress.json", {"stage": "加载布局模型（首次使用可能下载资源）", "percent": 0})
        layout = DocLayoutModel.load_onnx()
        if (job / "cancel").exists():
            raise RuntimeError("Translation cancelled")
        config = TranslationConfig(
            translator=translator, input_file=source, lang_in=data["sourceLanguage"],
            lang_out=data["targetLanguage"], doc_layout_model=layout,
            output_dir=output, working_dir=working, debug=False, capture_stages=True,
            skip_clean=True, no_dual=True, no_mono=False,
            watermark_output_mode=WatermarkOutputMode.NoWatermark,
            auto_extract_glossary=False, qps=performance["qps"],
            pool_max_workers=performance["concurrency"],
        )
        snapshots = {stage: config.working_dir / (stage + ".json.zst")
                     for stage in ("styles", "translation", "typesetting")}
        config.get_stage_capture_file_path = snapshots.get
        translation_stages = get_translation_stage(config)
        known_stages = {name for name, _weight in translation_stages}
        total_weight = sum(weight for _name, weight in translation_stages)
        translation_weight = 0
        for name, weight in translation_stages:
            if name == "Typesetting": break
            translation_weight += weight
        translation_end = 100 * translation_weight / total_weight if total_weight else None
        # Report native synchronous progress from both translation pools.
        def on_progress(**event):
            if (job / "cancel").exists():
                cancellation.set()
                config.cancel_translation()
                raise asyncio.CancelledError()
            if event.get("type") in ("progress_start", "progress_update", "progress_end"):
                stage = event.get("stage")
                if stage in known_stages:
                    diagnostic_stage(diagnostics, stage, backend=True)
                atomic_json(job / "progress.json", translation_progress(event, translation_end))

        diagnostic_stage(diagnostics, "translation")
        with watch_cancellation(job, provider_stop), watch_cancellation(job, cancellation, diagnostics), ProgressMonitor(
            translation_stages,
            progress_change_callback=on_progress,
            finish_callback=lambda **_event: None,
            report_interval=config.report_interval,
            cancel_event=cancellation,
        ) as monitor:
            try:
                result = do_translate(monitor, config)
            except (Exception, asyncio.CancelledError):
                if provider_state["error"] and provider_stop.is_set() and not (job / "cancel").exists():
                    raise ProviderJobError(provider_state["error"]) from None
                raise
        if provider_state["failed"] and not provider_state["successful"]:
            raise ProviderJobError(provider_state["error"])
        if (job / "cancel").exists():
            raise asyncio.CancelledError()
        if result is None or not result.mono_pdf_path:
            raise RuntimeError("BabelDOC did not produce a monolingual PDF")
        pdf = Path(result.mono_pdf_path).resolve(strict=True)
        if not pdf.is_relative_to(output):
            raise RuntimeError("BabelDOC PDF output escaped the job directory")
        warning = provider_state["error"]
        if english_to_chinese and warning is None:
            try:
                atomic_json(job / "progress.json", {"stage": "检查译文漏译", "percent": 90})
                check_capture_quality(snapshots["styles"], snapshots["translation"], quality, job, provider_stop)
            except IncompleteTranslationError as error:
                warning = safe_job_error(error, "translation")
            except Exception:
                warning = {"schemaVersion": 1, "stage": "translation", "code": "translation_quality_failed"}
        finalize_translation(
            source, pdf, snapshots["styles"], snapshots["translation"], snapshots["typesetting"],
            job, diagnostics, warning=warning,
        )
    finally:
        # Windows can briefly retain PDF/model handles. Never let a cleanup
        # PermissionError replace the actual translation error, or turn an
        # otherwise successful translation into a failed frontend job.
        # Failed/partial jobs retain their original working and output files in
        # the private job directory. Restart deletes queue history, not evidence.
        retained = not (job / "result.json").exists() or (job / "partial-warning.json").exists()
        diagnostics["artifactsRetained"] = retained
        if retained:
            try:
                atomic_json(job / "artifact-retention.json", {"schemaVersion": 1, "retained": True})
            except OSError:
                pass
        remaining = False
        for folder in (() if retained else (working, output)):
            for attempt in range(3):
                try:
                    shutil.rmtree(folder)
                    break
                except OSError:
                    if attempt == 2:
                        remaining = True
                    else:
                        await asyncio.sleep(0.2 * (attempt + 1))
        diagnostics["cleanupPending"] = remaining
        if remaining:
            # This file contains no exception messages, PDF text, paths or keys.
            try:
                atomic_json(job / "cleanup-warning.json", {
                    "message": "Temporary translation files could not be removed; retry after Zotero exits"
                })
            except OSError:
                pass


def safe_job_error(error, stage):
    """Return only whitelisted classifications; no provider messages, keys or PDF text."""
    if isinstance(error, ProviderJobError):
        return dict(error.safe_status)
    stages = {"backend_load", "model_load", "translation", "mapping", "publish"}
    stage = stage if stage in stages else "translation"
    if isinstance(error, IncompleteTranslationError) and error.quality is not None:
        # Copy numeric diagnostics only, even if a caller attached extra fields.
        quality = {key: value for key, value in error.quality.items()
                   if key in {"pending", "repaired", "remaining", "no_input", "no_chinese_reply",
                              "incomplete_compositions", "response_incomplete", "attempts"}
                   and type(value) is int and value >= 0}
        return {"schemaVersion": 1, "stage": stage, "code": "translation_untranslated", "quality": quality}
    codes = {
        "ScannedPDFError": "pdf_scanned", "ExtractTextError": "pdf_text_extraction",
        "InputFileGeneratedByBabelDOCError": "pdf_already_translated",
        "AuthenticationError": "api_auth", "PermissionDeniedError": "api_auth",
        "RateLimitError": "api_rate_limit", "APIConnectionError": "api_connection",
        "APITimeoutError": "api_timeout", "TimeoutError": "api_timeout",
        "ConnectTimeout": "api_timeout", "ReadTimeout": "api_timeout",
        "BadRequestError": "api_request", "NotFoundError": "api_request",
        "InternalServerError": "api_server", "MemoryError": "memory_exhausted",
        "IncompleteTranslationError": "translation_incomplete",
        "PermissionError": "storage_failure", "FileNotFoundError": "file_missing",
        "OSError": "storage_failure", "FileDataError": "pdf_invalid", "EmptyFileError": "pdf_invalid",
    }
    code = {"backend_load": "backend_load_failed", "model_load": "model_load_failed",
            "translation": "translation_failed", "mapping": "mapping_failed", "publish": "publish_failed"}[stage]
    seen = set()
    current = error
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        for cls in type(current).__mro__:
            if cls.__name__ in codes:
                code = codes[cls.__name__]
                break
        else:
            current = current.__cause__ or current.__context__
            continue
        break
    if stage == "model_load" and code in {"api_connection", "api_timeout", "api_request", "api_server"}:
        code = "model_download_failed"
    return {"schemaVersion": 1, "stage": stage, "code": code}


def safe_exception_diagnostics(error):
    """Only exception identifiers and code locations; no messages, source or locals."""
    known = {
        "ScannedPDFError", "ExtractTextError", "InputFileGeneratedByBabelDOCError",
        "ValueError", "RuntimeError", "ImportError", "ModuleNotFoundError",
        "AttributeError", "AssertionError", "TypeError", "OSError", "MemoryError",
        "ProviderJobError", "PermissionError", "FileNotFoundError", "TimeoutError",
        "AuthenticationError", "PermissionDeniedError", "RateLimitError",
        "APIConnectionError", "APITimeoutError", "ConnectTimeout", "ReadTimeout",
        "BadRequestError", "NotFoundError", "InternalServerError", "FileDataError",
        "EmptyFileError", "IncompleteTranslationError", "CancelledError",
        "KeyError", "IndexError", "ZeroDivisionError", "UnicodeEncodeError",
        "UnicodeDecodeError", "BrokenPipeError", "ConnectionError",
        "FzErrorSystem", "FzErrorFormat", "FzErrorArgument", "FzErrorGeneric",
        "FzErrorLibrary", "FzErrorLimit", "FzErrorUnsupported", "FzErrorTryLater",
    }
    chain, seen = [], set()
    current = error
    for _ in range(4):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        name = type(current).__name__
        entry = {"type": name if name in known else "UnknownError"}
        for key in ("errno", "winerror", "status_code", "code"):
            value = getattr(current, key, None)
            if type(value) is int:
                entry[key] = value
        frames = []
        trace = current.__traceback__
        while trace is not None:
            code = trace.tb_frame.f_code
            filename = Path(code.co_filename).name
            function = code.co_name
            # Never use traceback.format_exc(): it contains private error text
            # and source lines, which can include request bodies and keys.
            frames.append({
                "file": filename if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}\.py", filename) else "unknown",
                "function": function if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,119}", function) else "unknown",
                "line": trace.tb_lineno,
            })
            trace = trace.tb_next
        entry["frames"] = frames[-8:]
        chain.append(entry)
        current = current.__cause__ or current.__context__
    return {
        "exceptionType": chain[0]["type"],
        "exceptionChain": chain,
        "runtime": runtime_diagnostics(),
    }


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: worker.py <private-job-config>")
    # Remove the secret file before any model loading or network request.
    data, source, job = load_config(sys.argv[1])
    diagnostics = {"stage": "backend_load"}
    try:
        asyncio.run(run(data, source, job, diagnostics))
    except (Exception, asyncio.CancelledError) as error:
        status = ({"schemaVersion": 1, "stage": "cancelled", "code": "cancelled"}
                  if (job / "cancel").exists() else safe_job_error(error, diagnostics["stage"]))
        status.update(safe_exception_diagnostics(error))
        if diagnostics.get("operation") in ("pdf_save",):
            status["operation"] = diagnostics["operation"]
        if "backendStage" in diagnostics:
            status["backendStage"] = diagnostics["backendStage"]
        try:
            atomic_json(job / "error.json", status)
        except OSError:
            pass  # A full/locked disk must not trigger a traceback with the original API error.
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
