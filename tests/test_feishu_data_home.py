import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bluefish_agent.feishu_reader import private_root, ReadError


class DataHomeTests(unittest.TestCase):
    def test_installation_pins_home_across_desktop_environment_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            config = app / "app/integrations/feishu-runtime.json"
            config.parent.mkdir(parents=True)
            expected = app / "shared-data"
            config.write_text(json.dumps({"data_home": str(expected)}), encoding="utf-8")
            for local in ("desktop-appdata", "packaged-appdata"):
                with patch.dict(
                    os.environ, {"BLUEFISH_ROOT": tmp, "LOCALAPPDATA": local}, clear=True
                ):
                    self.assertEqual(private_root(), expected)

    def test_explicit_home_has_priority(self):
        with patch.dict(os.environ, {"BLUEFISH_FEISHU_HOME": "custom-home"}, clear=True):
            self.assertEqual(private_root(), Path("custom-home"))

    def test_bad_installation_configuration_fails_instead_of_creating_empty_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "app/integrations/feishu-runtime.json"
            config.parent.mkdir(parents=True)
            config.write_text('{"data_home":"relative/path"}', encoding="utf-8")
            with patch.dict(os.environ, {"BLUEFISH_ROOT": tmp}, clear=True):
                with self.assertRaises(ReadError):
                    private_root()
