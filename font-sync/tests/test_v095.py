"""font-sync 0.9.5：启动不再打扰用户。

`self_check()` 跑在插件进程 init 时。主程序启动为了挂右键菜单会把所有插件
拉起来一次，所以旧版一开软件就弹「还没设置 GitHub 库」—— 提示还正好压在
顶栏按钮上（用户 2026-11-19 截图）。这里钉住两件事：

① 没配置时**不弹 toast**（只写日志）；
② 用户主动点同步时的那句提示**还在**（`require_configured`），不能一并删掉 ——
   那是「你点了按钮但没配好」的正当反馈。
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import main as plugin_main  # noqa: E402


def _blank_state():
    return {"deviceId": "dev-test", "libraries": {}, "families": [], "pendingDeletes": []}


class StartupDoesNotNagTests(unittest.TestCase):
    def _run_self_check(self, configured):
        """跑一次 self_check，返回 (toast mock, log mock)。"""
        with mock.patch.object(plugin_main, "local_api") as api, \
                mock.patch.object(plugin_main.store, "configured", return_value=configured), \
                mock.patch.object(plugin_main.store, "current_account", return_value=(None, None)), \
                mock.patch.object(plugin_main.store, "load_config", return_value={}), \
                mock.patch.object(plugin_main.store, "load_state", return_value=_blank_state()), \
                mock.patch.object(plugin_main, "toast") as toasted, \
                mock.patch.object(plugin_main, "log") as logged:
            api.return_value.get.return_value = {"tokenName": "t", "permissions": []}
            plugin_main.self_check()
            return toasted, logged

    def test_unconfigured_self_check_is_silent(self):
        toasted, logged = self._run_self_check(configured=False)
        toasted.assert_not_called()
        self.assertTrue(
            any("未配置" in str(c.args[0]) for c in logged.call_args_list),
            "没配置时至少要在日志里留一句，排查「插件为什么没动作」时要用",
        )

    def test_configured_self_check_is_silent(self):
        toasted, _ = self._run_self_check(configured=True)
        toasted.assert_not_called()

    def test_manual_sync_still_warns(self):
        """用户主动点同步却没配置：必须有提示，且要把设置面板打开。"""
        with mock.patch.object(plugin_main.store, "configured", return_value=False), \
                mock.patch.object(plugin_main.store, "current_account", return_value=("me", "tok")), \
                mock.patch.object(plugin_main, "toast") as toasted, \
                mock.patch.object(plugin_main, "log"), \
                mock.patch.object(plugin_main, "open_settings_panel") as opened:
            self.assertFalse(plugin_main.require_configured())
            toasted.assert_called_once()
            opened.assert_called_once()


if __name__ == "__main__":
    unittest.main()
