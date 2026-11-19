"""font-sync 0.9.4：设备码登录「一键带码」。

手抄 8 位码是整条登录链路里最容易放弃的一步。GitHub 的验证页认
`?user_code=` 查询参数并自动填入（`gh` CLI 就是这么做的），所以插件
把「打开链接」和「填码」合成一步：用户只剩 Continue → Authorize。

这两条守的是同一件事：**链接里的码必须与界面上显示的码一致**，
否则用户看到 A、浏览器填的是 B，会以为是软件坏了。
"""

import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import verify  # noqa: E402


class DeviceLinkTests(unittest.TestCase):
    def test_appends_query_with_code(self):
        link = verify.device_link("https://github.com/login/device", "ABCD-1234")
        self.assertEqual(link, "https://github.com/login/device?user_code=ABCD-1234")

    def test_keeps_existing_query(self):
        link = verify.device_link("https://github.com/login/device?x=1", "ABCD-1234")
        self.assertIn("x=1", link)
        self.assertIn("user_code=ABCD-1234", link)
        self.assertIn("&user_code=", link, "已有查询串时要用 & 接")

    def test_empty_code_falls_back_to_plain_uri(self):
        # 没有码就老老实实给原地址：带上 `?user_code=` 反而会让 GitHub 拒绝
        self.assertEqual(
            verify.device_link("https://github.com/login/device", ""),
            "https://github.com/login/device",
        )
        self.assertEqual(verify.device_link("", "ABCD-1234"), "https://github.com/login/device?user_code=ABCD-1234")

    def test_panel_uses_complete_link_and_keeps_fallback(self):
        with io.open(os.path.join(HERE, "panel.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("r.verificationUriComplete", html, "面板要先试带码链接")
        self.assertIn("r.verificationUri ||", html, "老版本没有完链时仍要能退回")
        self.assertIn("navigator.clipboard.writeText(r.userCode", html, "顺手复制，换浏览器时能粘贴")


if __name__ == "__main__":
    unittest.main()
