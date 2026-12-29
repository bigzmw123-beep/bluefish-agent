"""Stable identities shared by execution and recovery; preserve existing hashes."""

from dataclasses import asdict
import hashlib
import json


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def task_id(request):
    payload = asdict(request) if not isinstance(request, dict) else request
    return digest(
        [payload["scope"], payload["agent"], payload["revision"], payload["epoch"], payload["goal"]]
    )


def invocation_id(request, action):
    return digest(
        [
            asdict(request.scope),
            request.agent,
            request.revision,
            request.epoch,
            request.goal,
            request.step,
            action,
        ]
    )
