# Deployment and operator guide

## Independent core

Use a new virtual environment and `pip install -e .` for the offline core. For a
locked optional dependency environment, use `uv sync --frozen --extra rag`.
The wheel and core do not require MaiBot or a Windows desktop. `examples/` contains
the embedding evaluator and panel integration asset.

## Current Windows integration

The installed memory plugin's `rag.py` is a compatibility shim importing
`bluefish_agent.adapters.legacy_memory`. The package must be installed into the
same interpreter as MaiBot. The current runtime uses the built wheel in its site-packages directory, rather than importing the working checkout. Rebuild and reinstall the wheel when changing the core.

The software gateway derives its installation root from its plugin path, overridable
with `BLUEFISH_ROOT`. Historical adapters still contain installation-specific paths;
they have not all been converted into a portable distribution. Full QQ/NapCat setup
and the account's normal login remain outside the standalone demo.

## Scoped client keys

Issue to a local file, not terminal output:

```sh
python -m bluefish_agent.manage --data-dir /path/to/software-plugin-data issue \
  --client local-ide --scope REAL_OWNER_SESSION_ID \
  --capability bluefish_view_profile --quota 10 --out-file /private/mcp-key
```

Use the real owner's scope resolved by the host, not a hand-computed hash. Configure
that MCP client with `BLUEFISH_MCP_CREDENTIAL_FILE=/private/mcp-key`. On Windows use
a private user directory with appropriate inherited ACLs; the module does not claim
to encrypt keys. Revoke using the same data directory:

```sh
python -m bluefish_agent.manage --data-dir /path/to/software-plugin-data revoke --client local-ide
```

No real client grants are issued by the demo or test suite.

## Recovering an uncertain write

Inspect the task checkpoint and external/local receipt. Only after verifying the
receipt may an operator call `Engine.resolve(task_id, step_index, verified_result)`.
The model-facing task tool intentionally does not expose manual resolution.
Cancel prevents subsequent steps; it cannot undo a write already sent.

## Backup and rollback

Back up both the application version and SQLite DBs via SQLite backup APIs. Do not
copy a live SQLite main file while ignoring WAL files. Restore compatibility shims
and plugin files from the timestamped engineering backup if rolling back. New
task/permission DBs are additive and may be retained as audit evidence.
