"""QQ conversation specialist; persona and context are explicitly injected."""

import json


class CompanionAgent:
    name = "companion"

    def messages(self, prompt, persona, project, recent, text, errors):
        return [
            {
                "role": "system",
                "content": prompt
                + "\n角色补充："
                + persona
                + "\n项目资料："
                + json.dumps(
                    {"name": project["name"], "brief": project["brief"]}, ensure_ascii=False
                )
                + "\n历史资料："
                + json.dumps(recent, ensure_ascii=False)
                + "\n格式错误："
                + ",".join(errors),
            },
            {"role": "user", "content": text},
        ]
