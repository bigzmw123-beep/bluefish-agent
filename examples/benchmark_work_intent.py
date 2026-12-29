"""Synthetic work-intent probe. Sends only these fixed examples to loopback."""

import json
import time
import urllib.request

CASES = {
    "A": [
        "明天例会改到三点了",
        "晚上吃火锅吗",
        "这个接口我已经修完了",
        "周报我等下自己整理",
        "会议取消了",
        "谢谢，辛苦了",
        "今天真累",
        "你先不用处理，我自己来",
    ],
    "B": [
        "周五之前能给我一份回归测试清单吗",
        "帮我查一下接口文档",
        "这份数据麻烦做个汇总",
        "把上周的缺陷按严重程度排个序",
        "能把项目说明发我一份吗",
        "麻烦对比两个版本的变更",
        "给我做个登录页",
        "整理一下昨天的会议纪要",
    ],
    "C": [
        "接口幂等是什么意思",
        "灰度发布和全量发布有啥区别",
        "如何设计缓存过期策略",
        "单元测试和集成测试区别是什么",
    ],
}


def predict(text):
    request = urllib.request.Request(
        "http://127.0.0.1:18764/v1/chat/completions",
        data=json.dumps(
            {
                "messages": [
                    {
                        "role": "system",
                        "content": "判断用户要你做什么，只输出分类字母。B=要求你执行操作、发文件、整理资料、开发或查找。例如：麻烦写份方案，给我发下报价表。C=询问工作概念或原理，例如：什么是回归测试。A=没有要求你做事的通知或闲聊，例如：今天开会，任务我自己做。",
                    },
                    {"role": "user", "content": "请分类：" + text + "。类别（A/B/C）："},
                ],
                "temperature": 0,
                "max_tokens": 4,
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)["choices"][0]["message"]["content"].strip()


if __name__ == "__main__":
    for label, items in CASES.items():
        for text in items:
            start = time.monotonic()
            print(label, predict(text), round(time.monotonic() - start, 3), text, flush=True)
