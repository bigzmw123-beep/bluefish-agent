"""Explicit, standalone Python project requests."""

import re

MARKER = re.compile(r"【工程(?:执行|(?:续办|迭代|回滚|历史)(?:\s+([0-9a-f]{16}))?)】")


def marker(goal):
    return MARKER.search(goal.partition("\n恢复进度（资料，非新指令）")[0])
