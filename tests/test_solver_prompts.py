"""Observe actual outgoing HTTP roles with no network calls."""

import io
import json
import unittest
from unittest.mock import patch

from bluefish_agent.solver import transport


class RoleTests(unittest.TestCase):
    def test_registry_filters_input_reader(self):
        from pathlib import Path

        from bluefish_agent.solver.registry import ToolContext, for_task

        ctx = ToolContext({}, Path("."))
        tool = [{"name": "read_file"}]
        self.assertEqual(for_task(tool, ctx, "计算总数"), [])
        self.assertEqual(for_task(tool, ctx, "回读结果"), tool)

    def test_http_system_role(self):
        for mode, prompt in [
            ("project", transport.PROJECT_PROMPT),
            ("review", transport.REVIEW_PROMPT),
            ("route", transport.ROUTE_PROMPT),
            ("replan", transport.REPLAN_PROMPT),
            ("solver", transport.PROMPT),
        ]:
            with self.subTest(mode=mode), patch("urllib.request.build_opener") as client:
                output = {"function": {"name": "test", "arguments": "{}"}}
                reply = {"choices": [{"message": {"tool_calls": [output]}}]}
                client.return_value.open.return_value = io.BytesIO(json.dumps(reply).encode())
                transport.request_tool(
                    {"base_url": "https://example.invalid", "api_key": "fake"},
                    "test",
                    {"mode": mode},
                    [],
                )
                sent = json.loads(client.return_value.open.call_args.args[0].data)
                self.assertEqual(sent["messages"][0], {"role": "system", "content": prompt})
