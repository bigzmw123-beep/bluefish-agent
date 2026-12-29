import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bluefish_agent.solver.sandbox import python_solve, tools


class SolverSandboxTests(unittest.TestCase):
    def test_group_calculation_and_separate_checks(self):
        answer = tools()[0]["run"](
            None,
            code="""x = data["甲"]
y = data["乙"]
total = sum(x) + sum(y)
n = len(x) + len(y)
result = {"a": sum(x), "b": sum(y), "n": n, "mean": total / n}""",
            tests="""assert total == 82
assert 5 == result['n']
assert round(result['mean'], 1) == 16.4""",
            data_json='{"甲":[12,18,24],"乙":[11,17]}',
        )
        self.assertEqual(answer["result"], {"a": 54, "b": 28, "n": 5, "mean": 16.4})
        self.assertEqual(answer["tests_passed"], 3)

    def test_filter_loop_and_comprehension(self):
        answer = python_solve(
            None,
            """positive = [i for i in data if i > 0]
result=0
for k in range(len(positive)):
    if positive[k] % 2 == 0:
        result += positive[k] ** 2
""",
            "assert 0 <= result < 100 and 2 in positive",
            "[-1,1,2,4]",
        )
        self.assertEqual(answer["result"], 20)

    def test_failed_assertion_does_not_escape_or_leak_state(self):
        with self.assertRaisesRegex(ValueError, "tests 第 2 行"):
            python_solve(None, "previous=4\nresult=previous", "assert result==4\nassert result==5")
        with self.assertRaisesRegex(ValueError, "未定义变量"):
            python_solve(None, "result=previous")
        self.assertEqual(python_solve(None, "result=5", "assert result==5")["result"], 5)

    def test_invalid_code_and_runtime_errors_fail_explicitly(self):
        for code in ("answer=4", "result=)", "result=1/0", "result=float('NaN')", "result=1e309"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                python_solve(None, code)
        with self.assertRaisesRegex(ValueError, "tests 只允许 assert"):
            python_solve(None, "result=1", "result=2\nassert result==2")

    def test_data_errors_do_not_echo_the_document(self):
        with self.assertRaises(ValueError) as caught:
            python_solve(
                None, "result=int(data)", data_json=json.dumps("private-document-contents")
            )
        self.assertNotIn("private-document-contents", str(caught.exception))

    def test_external_effects_have_no_instruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "probe"
            programs = [
                "import os\nresult=0",
                "result=globals()",
                "result=data.__class__",
                "result=(lambda:1)()",
                f"result=open({str(target)!r},'w')",
                "if False:\n    result=open('unreachable')\nresult=2",
                "result=eval('1+1')",
                "result=__import__('socket')",
                "data[0]=3\nresult=data",
                "while True:\n    result=1",
            ]
            for code in programs:
                with self.subTest(code=code), self.assertRaises(ValueError):
                    python_solve(None, code, data_json="[1]")
            self.assertFalse(target.exists())

    def test_resource_limits(self):
        cases = [
            "result=2**10000000",
            "result=range(100000000)",
            "result='abc'*100000000",
            "result=[0]\nfor i in range(50):\n    result=[result,result]",
            "result=0\nfor i in range(1000):\n    for j in range(1000):\n        result+=1",
            "result=0" + " " * 5000,
        ]
        for code in cases:
            with self.subTest(code=code), self.assertRaises(ValueError):
                python_solve(None, code)
        with self.assertRaises(ValueError):
            python_solve(None, "result=data", data_json="[" * 50 + "0" + "]" * 50)

    def test_worker_timeout_does_not_affect_new_requests(self):
        with (
            patch("bluefish_agent.solver.sandbox._TIMEOUT", 0),
            self.assertRaisesRegex(ValueError, "超时"),
        ):
            python_solve(None, "result=sum(range(1024))")
        self.assertEqual(python_solve(None, "result=42")["result"], 42)
