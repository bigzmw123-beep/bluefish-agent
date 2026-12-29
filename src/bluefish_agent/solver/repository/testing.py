"""Run a fixed list of unittest modules in a fresh offline Docker tmpfs."""

from ..docker_tool import _isolated
from ..project.contract import encode
from .snapshot import RepoError

_RUNNER = r"""
import contextlib,hashlib,importlib.util,json,os,sys,unittest
data=json.load(sys.stdin.buffer)
for name,source in data["files"].items():
    os.makedirs(os.path.dirname(name) or ".",exist_ok=True)
    with open(name,"xb") as out:out.write(source.encode())
sys.path[:0]=["/work/src","/work","/work/tests"]
class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.ids=[]
    def startTest(self,test):
        self.ids.append(test.id())
        super().startTest(test)
with contextlib.redirect_stdout(sys.stderr):
    suite=unittest.TestSuite()
    for i,path in enumerate(data["tests"]):
        name="_bluefish_test_"+str(i)
        spec=importlib.util.spec_from_file_location(name,path)
        module=importlib.util.module_from_spec(spec)
        sys.modules[name]=module
        spec.loader.exec_module(module)
        part=unittest.defaultTestLoader.loadTestsFromModule(module)
        if not part.countTestCases():raise ValueError("no tests")
        suite.addTests(part)
    result=Result()
    suite.run(result)
    errors=result.failures+result.errors
    detail=[t.id()[:160]+"\n"+text[-700:] for t,text in errors[:3]]
    report=dict(total=result.testsRun,failed=len(errors),details=detail,
        ok=result.wasSuccessful(),skipped=len(result.skipped)+len(result.expectedFailures),
        ids=hashlib.sha256(json.dumps(sorted(result.ids)).encode()).hexdigest())
print(json.dumps(dict(result=report,tests_passed=0),ensure_ascii=False))
"""


def run(ctx, *, files, tests, config):
    report = _isolated(
        ctx, config, encode({"files": files, "tests": tests}), _RUNNER, project=True
    )["result"]
    if (
        not isinstance(report, dict)
        or type(report.get("total")) is not int
        or report["total"] <= 0
        or report.get("skipped") != 0
        or type(report.get("failed")) is not int
        or report.get("ok") is not (report["failed"] == 0)
        or not isinstance(report.get("ids"), str)
        or len(report["ids"]) != 64
        or not isinstance(report.get("details"), list)
    ):
        raise RepoError("测试未运行、含跳过用例或报告不完整，请核对测试环境")
    return report
