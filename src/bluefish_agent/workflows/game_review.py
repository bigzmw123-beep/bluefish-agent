from pathlib import Path
import hashlib, json
from ..tasks import Engine, Step


def game_review(directory, retrieve, summarize, remember, tracer=None):
    """Fixed workflow with injected real or mocked adapters; no arbitrary tool execution."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)

    async def read(ctx):
        records = await retrieve(ctx["input"]["scope"], ctx["input"]["query"])
        if not records or not records.get("success"):
            raise ValueError("No verified source material")
        return records

    async def generate(ctx):
        result = await summarize(ctx["input"]["query"], ctx["results"]["retrieve"])
        if not isinstance(result, str) or not 5 <= len(result) <= 1800:
            raise ValueError("Invalid generated review")
        return {"text": result, "sources": ctx["results"]["retrieve"]}

    async def save(ctx):
        path = directory / (ctx["task_id"] + ".json")
        raw = json.dumps(ctx["results"]["summarize"], ensure_ascii=False, indent=2).encode("utf-8")
        if path.exists() and path.read_bytes() != raw:
            raise ValueError("Artifact identity conflict")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
        return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}

    async def verify(ctx):
        receipt = ctx["results"]["save"]
        if hashlib.sha256(Path(receipt["path"]).read_bytes()).hexdigest() != receipt["sha256"]:
            raise ValueError("Artifact verification failed")
        return {"verified": True}

    async def write_memory(ctx):
        if not ctx["results"]["verify"]["verified"]:
            raise ValueError("Missing verification")
        await remember(ctx["input"]["scope"], ctx["task_id"], ctx["results"]["summarize"]["text"])
        return {"recorded": True}

    return Engine(
        directory / "tasks.sqlite3",
        [
            Step("retrieve"),
            Step("summarize", timeout=90),
            Step("save", True),
            Step("verify"),
            Step("remember", True),
        ],
        {
            "retrieve": read,
            "summarize": generate,
            "save": save,
            "verify": verify,
            "remember": write_memory,
        },
        tracer,
    )
