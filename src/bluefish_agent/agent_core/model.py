"""JSON model transport; no QQ/Feishu tools, prompts, memory or permissions."""

import json
import urllib.request
from .model_telemetry import OBSERVER


class DecisionError(RuntimeError):
    pass


class InvalidDecision(DecisionError):
    """A returned model output failed validation; no tool has been dispatched."""


def json_decision(provider, model, prompt, context, allowed_actions):
    observation = OBSERVER.get()
    usage = None
    state = "failed"
    error_type = "interrupted"
    try:
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": 1200,
        }
        if provider.get("disable_thinking"):
            body["thinking"] = {"type": "disabled"}
        raw = json.dumps(body).encode()
        if observation:
            observation.start(model, provider.get("name", "configured-provider"), len(raw))
        request = urllib.request.Request(
            provider["base_url"].rstrip("/") + "/chat/completions",
            data=raw,
            headers={
                "Authorization": "Bearer " + provider["api_key"],
                "Content-Type": "application/json",
            },
        )
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request, timeout=90
        ) as response:
            reply = json.load(response)
        usage = reply.get("usage")
        value = json.loads(reply["choices"][0]["message"]["content"])
        if not isinstance(value, dict) or value.get("action") not in allowed_actions:
            raise InvalidDecision("invalid decision")
        state = "completed"
        error_type = ""
        return value
    except Exception as exc:
        error_type = type(exc).__name__
        if isinstance(exc, (InvalidDecision, json.JSONDecodeError)):
            raise InvalidDecision("model output unavailable") from None
        raise DecisionError("model decision unavailable") from None
    finally:
        if observation:
            observation.finish(state, usage, error_type)
