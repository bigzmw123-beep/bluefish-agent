"""Document verification, material handback and delivery; no message classification."""

from ...feishu_reader import ReadError
from .document_quality import body_quality


class DocumentDelivery:
    def __init__(
        self, inbox, tools, save, clarify, defer_responsibility, delivery_permissions, delegate
    ):
        self.inbox, self.tools, self.save = inbox, tools, save
        self.clarify, self.defer_responsibility = clarify, defer_responsibility
        self.delivery_permissions, self.delegate = delivery_permissions, delegate

    def execute(self, account, task, data, action, execution_materials=None):
        urls = action.get("urls", [])
        if any(str(u).startswith("attachment:") for u in urls) and not data.get("material_need"):
            self.clarify(account, task, data, "附件已收到。需要我对这份文件做什么？")
            return True
        verification = action.get("verification", [])
        evidence = {
            item["argument"]: str(item["result"].get("content", ""))
            for item in data["steps"]
            if item.get("tool") == "read_doc"
        }
        verified = {
            v.get("url")
            for v in verification
            if isinstance(v, dict)
            and isinstance(v.get("quote"), str)
            and len(v["quote"]) >= 8
            and v["quote"] in evidence.get(v.get("url"), "")
        }
        if (
            not isinstance(urls, list)
            or not urls
            or any(
                u not in data["checked"]
                or u not in verified
                or body_quality(evidence.get(u, "")) != "body"
                for u in urls
            )
        ):
            if self.defer_responsibility(account, task, data, "unverified_document"):
                return True
            self.clarify(account, task, data, "还没确认到对应文档，有链接吗？")
            return True
        if data.get("material_need") and execution_materials:
            documents = self.verified_documents(data, urls, verification)
            try:
                execution_materials.prepare(account, task, data, documents)
            except ReadError:
                self.clarify(account, task, data, "资料还不满足缺口，请补充对应版本和必含内容。")
                return True
            # Resume via the same logical task. A new isolated run restores verified files.
            data["used_material_urls"] = list(
                dict.fromkeys(data.get("used_material_urls", []) + urls)
            )
            if not self.delivery_permissions(account, task, data, urls, action):
                return True
            data["revision"] = data.get("revision", 0) + 1
            data.pop("material_need", None)
            data.pop("permission_wait", None)
            data.pop("pending", None)
            if not self.save(account, task, "acting", data):
                return False
            self.delegate(account, task, data)
            self.save(account, task, "delegated", data)
            return True
        if not self.delivery_permissions(account, task, data, urls, action):
            return True
        # Deliver verified links only, never arbitrary model-generated claims.
        self.inbox.complete(
            task,
            data["claim"],
            "找到了，链接在这：\n" + "\n".join(urls),
            delivery_key="ta-" + task + "-r" + str(data.get("revision", 0)),
        )
        self.save(account, task, "completed", data)
        return True

    def verified_documents(self, data, urls, verification=()):
        documents = []
        for url in urls:
            step = next(
                (
                    s
                    for s in reversed(data["steps"])
                    if s.get("tool") == "read_doc" and s.get("argument") == url
                ),
                None,
            )
            if step and isinstance(step.get("result", {}).get("content"), str):
                check = next((v for v in verification if v.get("url") == url), {})
                documents.append(
                    {
                        "url": url,
                        "content": step["result"]["content"],
                        "quote": check.get("quote", ""),
                        "version": check.get("version", ""),
                    }
                )
        return documents
