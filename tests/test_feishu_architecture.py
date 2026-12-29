"""Dependency rules: reusable core and sibling business policies stay independent."""

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "src" / "bluefish_agent"


def imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield node.module or ""


class DependencyTests(unittest.TestCase):
    def test_specialist_and_runtime_layers_do_not_import_channel_business(self):
        for directory in ("agents", "contracts", "supervisor"):
            for path in (ROOT / directory).rglob("*.py"):
                for name in imports(path):
                    self.assertFalse(
                        any(word in name.split(".") for word in ("business", "feishu", "qq")),
                        str(path) + ": " + name,
                    )

    def test_specialists_do_not_directly_import_each_other(self):
        peers = {"research", "collaboration", "execution", "companion"}
        for role in peers:
            for path in (ROOT / "agents" / role).rglob("*.py"):
                for name in imports(path):
                    self.assertFalse(
                        (set(name.split(".")) & peers) - {role}, str(path) + ": " + name
                    )

    def test_core_does_not_import_channel_business(self):
        for path in (ROOT / "agent_core").glob("*.py"):
            for name in imports(path):
                self.assertFalse(
                    any(word in name.split(".") for word in ("business", "feishu", "qq")),
                    str(path) + ": " + name,
                )

    def test_feishu_workflows_do_not_import_qq_or_legacy_facades(self):
        for path in (ROOT / "business" / "feishu").glob("*.py"):
            for name in imports(path):
                self.assertFalse(
                    any(
                        word in name.split(".")
                        for word in ("qq", "personal_coordinator", "personal_tools")
                    ),
                    str(path) + ": " + name,
                )

    def test_extracted_services_do_not_import_coordinator(self):
        for module in (
            "reply_recovery",
            "permission_workflow",
            "colleague_inquiry",
            "document_delivery",
        ):
            for name in imports(ROOT / "business" / "feishu" / (module + ".py")):
                self.assertNotIn("coordinator", name.split("."))
