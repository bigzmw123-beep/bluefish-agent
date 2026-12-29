"""Deployment paths, separate from workflow policy and credentials."""

from dataclasses import dataclass
import os
from pathlib import Path
from ..feishu_reader import private_root


@dataclass(frozen=True)
class FeishuPaths:
    application: Path
    data: Path
    cli: Path

    @classmethod
    def from_environment(cls):
        application = Path(os.environ.get("BLUEFISH_ROOT", "D:/QQ-AI"))
        data = (
            Path(os.environ["BLUEFISH_FEISHU_DATA"])
            if os.environ.get("BLUEFISH_FEISHU_DATA")
            else private_root() / "bluefish-channel"
        )
        cli = Path(
            os.environ.get(
                "BLUEFISH_LARK_CLI",
                str(application / "tools/feishu-cli/node_modules/@larksuite/cli/bin/lark-cli.exe"),
            )
        )
        return cls(application, data, cli)
