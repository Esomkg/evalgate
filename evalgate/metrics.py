"""Per-request CloudWatch metrics in Embedded Metric Format (EMF).

Each /ask writes one JSON line to stdout. The ECS awslogs driver ships it to CloudWatch Logs, which
extracts the metrics into the `EvalGate` namespace: no agent, no PutMetricData calls, no extra IAM.
The same line is queryable in Logs Insights (model, prompt version, trace id).
"""

import json
import sys
import threading
import time

from evalgate.config import get_settings
from evalgate.evals import REFUSAL_PATTERN
from evalgate.rag import Answer

NAMESPACE = "EvalGate"
UNITS = {
    "Requests": "Count",
    "Errors": "Count",
    "LatencyMs": "Milliseconds",
    "InputTokens": "Count",
    "OutputTokens": "Count",
    "CostUSD": "None",
    "Refused": "Count",
    "Fallback": "Count",
    "GuardrailBlocked": "Count",
    "ThumbsUp": "Count",
    "ThumbsDown": "Count",
}


_lock = threading.Lock()


def _emit(record: dict) -> None:
    # Plain stdout, no log prefix: CloudWatch only extracts EMF from log events that are pure JSON.
    # One write per record under a lock: /ask runs in a threadpool, and print() writes the newline
    # separately, so concurrent requests could otherwise merge two records into one invalid line.
    line = json.dumps(record) + "\n"
    with _lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def emf(route: str, values: dict[str, float], **properties) -> dict:
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [["Route"], []],
                    "Metrics": [{"Name": k, "Unit": UNITS[k]} for k in values],
                }
            ],
        },
        "Route": route,
        **properties,
        **values,
    }


def record_answer(
    answer: Answer, route: str, fallback: bool, trace_id: str | None = None, request_id: str | None = None
) -> dict:
    values = {
        "Requests": 1,
        "Errors": 0,
        "LatencyMs": answer.latency_ms,
        "InputTokens": answer.input_tokens,
        "OutputTokens": answer.output_tokens,
        "Refused": int(bool(REFUSAL_PATTERN.search(answer.answer))),
        "Fallback": int(fallback),
        "GuardrailBlocked": int(answer.guardrail is not None),
    }
    if answer.cost_usd is not None:
        values["CostUSD"] = answer.cost_usd
    props = {
        "ModelId": answer.model_id,
        "PromptVersion": answer.prompt_version,
        "TraceId": trace_id,
        "RequestId": request_id,
        "Version": get_settings().version,
    }
    if answer.guardrail:
        props["Guardrail"] = answer.guardrail
    record = emf(route, values, **props)
    _emit(record)
    return record


def record_feedback(route: str, rating: str, request_id: str) -> dict:
    record = emf(route, {"ThumbsUp": int(rating == "up"), "ThumbsDown": int(rating == "down")}, RequestId=request_id)
    _emit(record)
    return record


def record_error(route: str, error: Exception) -> dict:
    record = emf(route, {"Requests": 1, "Errors": 1}, ErrorType=type(error).__name__)
    _emit(record)
    return record
