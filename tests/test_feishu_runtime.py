import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,AsyncMock
from bluefish_agent.runtime.paths import FeishuPaths
from bluefish_agent.runtime.locking import service_lock


class RuntimeTests(unittest.TestCase):
    def test_custom_installation_does_not_keep_hardcoded_cli(self):
        with patch.dict(os.environ,{'BLUEFISH_ROOT':'E:/Fish','LOCALAPPDATA':'E:/private'},clear=True):
            paths=FeishuPaths.from_environment()
        self.assertEqual(paths.cli,Path('E:/Fish/tools/feishu-cli/node_modules/@larksuite/cli/bin/lark-cli.exe'))

    def test_explicit_paths_override_defaults(self):
        with patch.dict(os.environ,{'BLUEFISH_FEISHU_DATA':'E:/private/fish','BLUEFISH_LARK_CLI':'E:/tools/lark.exe'},clear=True):
            paths=FeishuPaths.from_environment()
        self.assertEqual(paths.data,Path('E:/private/fish'));self.assertEqual(paths.cli,Path('E:/tools/lark.exe'))

    def test_failed_startup_releases_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'service.lock'
            with self.assertRaises(ValueError):
                with service_lock(path):raise ValueError('startup failed')
            with service_lock(path):pass

    def test_importing_composition_does_not_start_clients_or_read_credentials(self):
        module=importlib.import_module('bluefish_agent.runtime.feishu')
        with patch('pathlib.Path.read_text',side_effect=AssertionError('import read runtime data')):
            importlib.reload(module)
        self.assertTrue(callable(module.run))


class LegacyEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_launch_command_forwards_to_composition_root(self):
        from bluefish_agent.feishu_agent import run
        with patch('bluefish_agent.runtime.feishu.run',new_callable=AsyncMock) as start:
            await run()
            start.assert_awaited_once_with()
