"""A bounded interpreter for a small Python subset, with JSON-only process I/O.

This is not an OS sandbox for arbitrary Python. The worker parses source into data
and walks a fixed grammar. No Python bytecode from the request is run.
"""

import ast
import json
import math
import operator
import os
import subprocess
import sys
from pathlib import Path

_MAX_CODE = 4096
_MAX_TESTS = 2048
_MAX_DATA = 12000
_MAX_ITEMS = 1024
_MAX_STEPS = 50000
_TIMEOUT = 4

_MATH = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Not: operator.not_}


class _Rejected(ValueError):
    """A diagnostic safe to send to the caller."""


def _range(*args):
    sequence = range(*args)
    if len(sequence) > _MAX_ITEMS:
        raise _Rejected("range 超过上限")
    return list(sequence)


_BUILTINS = {
    "abs": abs,
    "round": round,
    "len": len,
    "sum": sum,
    "min": min,
    "max": max,
    "range": _range,
    "sorted": sorted,
    "all": all,
    "any": any,
    "int": int,
    "float": float,
}
_GRAMMAR = {
    ast.Module,
    ast.Assign,
    ast.AugAssign,
    ast.If,
    ast.For,
    ast.Assert,
    ast.Constant,
    ast.Name,
    ast.Store,
    ast.Load,
    ast.Subscript,
    ast.List,
    ast.Dict,
    ast.ListComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.IfExp,
    ast.Call,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.And,
    ast.Or,
    *_MATH,
    *_UNARY,
    ast.In,
    ast.NotIn,
    *_COMPARE,
}


def _parse(source, tests=False):
    tree = ast.parse(source, mode="exec")
    if tests and any(not isinstance(stmt, ast.Assert) for stmt in tree.body):
        raise _Rejected("tests 只允许 assert")
    for i, node in enumerate(ast.walk(tree)):
        if i >= 800:
            raise _Rejected("程序结构过大")
        if type(node) not in _GRAMMAR:
            raise _Rejected("不支持的语法 " + type(node).__name__)
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise _Rejected("不可使用私有名称")
        if isinstance(node, ast.Call) and (
            not isinstance(node.func, ast.Name) or node.func.id not in _BUILTINS or node.keywords
        ):
            raise _Rejected("仅允许指定内置计算函数和位置参数")
        if isinstance(node, (ast.ListComp, ast.GeneratorExp)) and len(node.generators) != 1:
            raise _Rejected("推导式仅允许一层循环")
        if isinstance(node, ast.comprehension) and node.is_async:
            raise _Rejected("不允许异步推导式")
        if isinstance(node, ast.Assert) and node.msg:
            raise _Rejected("请使用不带消息的 assert")
        if isinstance(node, ast.Assign):
            if len(node.targets) != 1:
                raise _Rejected("一次只能给一个变量赋值")
            target = node.targets[0]
        elif isinstance(node, (ast.AugAssign, ast.For, ast.comprehension)):
            target = node.target
        else:
            continue
        if not isinstance(target, ast.Name) or target.id in _BUILTINS or target.id == "data":
            raise _Rejected("仅可给普通变量赋值")
    return tree.body


class _Interpreter:
    def __init__(self):
        self.steps = 0
        self.volume = 0
        self.line = 1

    def tick(self, node):
        self.line = node.lineno
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise _Rejected("超过执行步数上限")

    def checked(self, value):
        # Charge the expanded tree before copying/serialising repeated references.
        start = self.volume

        def visit(item, depth):
            self.volume += 1
            if depth > 12 or self.volume - start > 16384 or self.volume > 500000:
                raise _Rejected("数据体积或深度超限")
            if type(item) is str:
                self.volume += len(item.encode("utf-8"))
                if self.volume - start > 16384:
                    raise _Rejected("字符串过大")
            elif type(item) in (list, dict):
                if len(item) > _MAX_ITEMS:
                    raise _Rejected("集合超过上限")
                if type(item) is dict:
                    for key, child in item.items():
                        if type(key) is not str:
                            raise _Rejected("对象键须为字符串")
                        visit(key, depth + 1)
                        visit(child, depth + 1)
                else:
                    for child in item:
                        visit(child, depth + 1)
            elif type(item) is int:
                if item.bit_length() > 256:
                    raise _Rejected("整数过大")
            elif type(item) is float:
                if not math.isfinite(item):
                    raise _Rejected("数值必须有限")
            elif type(item) not in (bool, type(None)):
                raise _Rejected("仅可处理 JSON 类型")

        visit(value, 0)
        return value

    def binary(self, op, left, right):
        if isinstance(op, ast.Add) and type(left) is type(right) and type(left) in (str, list):
            return self.checked(left + right)
        if type(left) not in (int, float) or type(right) not in (int, float):
            raise _Rejected("仅可运算数字或拼接同类列表、字符串")
        if isinstance(op, ast.Pow) and (type(right) is not int or abs(right) > 64):
            raise _Rejected("指数须为绝对值不超过 64 的整数")
        return self.checked(_MATH[type(op)](left, right))

    def expression(self, node, env):
        self.tick(node)

        def read(n):
            return self.expression(n, env)

        if isinstance(node, ast.Constant):
            return self.checked(node.value)
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise _Rejected("未定义变量 " + node.id[:60])
            return env[node.id]
        if isinstance(node, ast.List):
            return self.checked([read(child) for child in node.elts])
        if isinstance(node, ast.Dict):
            if None in node.keys:
                raise _Rejected("不支持解包")
            return self.checked({read(k): read(v) for k, v in zip(node.keys, node.values)})
        if isinstance(node, ast.Subscript):
            return read(node.value)[read(node.slice)]
        if isinstance(node, ast.BinOp):
            return self.binary(node.op, read(node.left), read(node.right))
        if isinstance(node, ast.UnaryOp):
            return self.checked(_UNARY[type(node.op)](read(node.operand)))
        if isinstance(node, ast.BoolOp):
            for child in node.values:
                current = read(child)
                if bool(current) == isinstance(node.op, ast.Or):
                    break
            return current
        if isinstance(node, ast.Compare):
            left = read(node.left)
            for op, child in zip(node.ops, node.comparators):
                right = read(child)
                if isinstance(op, (ast.In, ast.NotIn)):
                    passed = (left in right) == isinstance(op, ast.In)
                else:
                    passed = _COMPARE[type(op)](left, right)
                if not passed:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return read(node.body if read(node.test) else node.orelse)
        if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
            gen = node.generators[0]
            local = env.copy()
            output = []
            for item in read(gen.iter):
                self.tick(node)
                local[gen.target.id] = item
                if all(self.expression(cond, local) for cond in gen.ifs):
                    output.append(self.expression(node.elt, local))
                    if len(output) > _MAX_ITEMS:
                        raise _Rejected("推导式过长")
            return self.checked(output)
        if isinstance(node, ast.Call):
            args = [read(arg) for arg in node.args]
            return self.checked(_BUILTINS[node.func.id](*args))
        raise _Rejected("不支持的表达式")

    def block(self, body, env):
        def read(n):
            return self.expression(n, env)

        for stmt in body:
            self.tick(stmt)
            if isinstance(stmt, ast.Assign):
                env[stmt.targets[0].id] = read(stmt.value)
            elif isinstance(stmt, ast.AugAssign):
                env[stmt.target.id] = self.binary(stmt.op, read(stmt.target), read(stmt.value))
            elif isinstance(stmt, ast.If):
                self.block(stmt.body if read(stmt.test) else stmt.orelse, env)
            elif isinstance(stmt, ast.For):
                for item in read(stmt.iter):
                    self.tick(stmt)
                    env[stmt.target.id] = item
                    self.block(stmt.body, env)
                self.block(stmt.orelse, env)
            elif isinstance(stmt, ast.Assert):
                if not read(stmt.test):
                    raise _Rejected("断言失败")
            else:
                raise TypeError("不支持的语句")


def _worker(request):
    machine = _Interpreter()
    section = "data_json"
    try:
        env = {"data": machine.checked(json.loads(request["data_json"]))}
        section = "code"
        machine.block(_parse(request["code"]), env)
        if "result" not in env:
            raise _Rejected("请将结果赋值给 result")
        section = "tests"
        checks = _parse(request["tests"], tests=True)
        machine.block(checks, env)
        response = {"result": env["result"], "tests_passed": len(checks), "steps": machine.steps}
        if len(json.dumps(response, ensure_ascii=False).encode()) > 12000:
            raise _Rejected("输出过大")
        return response
    except (
        ValueError,
        TypeError,
        ArithmeticError,
        LookupError,
        RecursionError,
        SyntaxError,
    ) as exc:
        # Do not surface host tracebacks or reflect the input document in errors.
        reason = str(exc)[:120] if isinstance(exc, _Rejected) else type(exc).__name__
        return {
            "error": f"{section} 第 {getattr(exc, 'lineno', None) or machine.line} 行，{reason}"
        }


def python_solve(ctx, code, tests="", data_json="null"):
    for text, size in ((code, _MAX_CODE), (tests, _MAX_TESTS), (data_json, _MAX_DATA)):
        if not isinstance(text, str) or len(text) > size:
            raise _Rejected("程序、测试或 JSON 输入长度超限")
    payload = json.dumps({"code": code, "tests": tests, "data_json": data_json}).encode()
    interpreter = Path(sys.executable)
    if os.name == "nt" and interpreter.name.lower() == "pythonw.exe":
        interpreter = interpreter.with_name("python.exe")
    try:
        out = subprocess.run(
            [str(interpreter), "-I", "-S", "-B", str(Path(__file__).resolve())],
            check=False,
            input=payload,
            capture_output=True,
            timeout=_TIMEOUT,
            env={k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise _Rejected("计算超时，已停止子进程") from None
    if out.returncode or not out.stdout:
        raise _Rejected("受限子进程未完成")
    response = json.loads(out.stdout)
    if "error" in response:
        raise _Rejected(response["error"])
    return response


def tools():
    return [
        {
            "name": "python_solve",
            "description": "受限 Python 计算并执行断言，最后赋值 result。支持 JSON 数据、变量、四则、比较、if、for、单层列表推导、索引和 "
            + ", ".join(_BUILTINS)
            + "。禁止导入、属性、文件、网络、函数定义和 print。例 result = sum(data)",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "maxLength": _MAX_CODE,
                        "description": "计算代码，须赋值 result。",
                    },
                    "data_json": {
                        "type": "string",
                        "maxLength": _MAX_DATA,
                        "description": "注入变量 data 的 JSON 字符串，例如 [1,2,3]。",
                    },
                    "tests": {
                        "type": "string",
                        "maxLength": _MAX_TESTS,
                        "description": "独立断言，每行一条，例如 assert result == 6。",
                    },
                },
                "required": ["code"],
                "additionalProperties": False,
            },
            "run": python_solve,
        }
    ]


if __name__ == "__main__":
    print(json.dumps(_worker(json.load(sys.stdin.buffer))))
