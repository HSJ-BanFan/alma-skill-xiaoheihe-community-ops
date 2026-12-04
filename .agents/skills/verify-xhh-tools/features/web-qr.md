# Web 原生扫码离线验证

产品契约见 [扫码登录参考](../../../../references/web-qr.md)。本页只验证合成行为，不申请真实二维码，不读写真实账号库。

| 行为 | 产品入口 | 验证 |
| --- | --- | --- |
| 未登录 Web 参数、签名、Cookie、状态机、两次核验与停止边界 | `WebAuthSession.login` | `tests/test_web_auth.py` |
| schema 1/2/3 兼容、独立 Web context、revision 和恢复 | `AccountStore.save_login/get_config`、`XhhConfig.from_file/save` | `tests/test_web_context.py` |
| CLI 方法、合法输入前置、私有 PNG 和退出清理 | `account login --method web-qr` | `tests/test_web_qr_cli.py` |
| 最终 PNG 独立解码，特殊与长内容 | stdlib PNG 与 vendored Nayuki | 同上，测试环境 `zxing-cpp==2.3.0` |
| 实际脚本零安装登录、新进程恢复和 SDK 登录 | `scripts/xhh.py`、SDK 包根导出 | `tests/verify_web_qr.py` |
| wheel 安装后恢复 | `xhh`、`xiaoheihe_tools.xhh_sdk` | `tests/verify_web_qr.py --installed`，仅隔离安装环境 |
| 保存上下文后的帖子 website 读取 | `post --reader website`、`Browser.website` | `tests/test_browser_web_context.py`，合成受保护账号、HTTP 与拒绝联网守卫 |

按验证 Skill 清除全部 `XHH_*` 和 `PYTHONPATH`，显式注入仓外空 `XHH_DATA_DIR`。运行上述真实测试及 full suite、portable、docs。runner 自身提供合成 HTTP handler 与合成安全后端，产品没有绕过身份或安全存储的测试开关。

真实认证、TTL 单位、全新设备无头初始化和跨系统原生安全后端实测仍为 UNVERIFIED。本片没有迁移真实账号。根 AGENTS 缺口保持。

旧 schema 1～4 的 Web 会话与 context 保留性由 `tests/test_web_only_accounts.py` 验证，使用合成旧 App 字段并断言读取不改写库。旧 App-only 凭据不会转换成 Web。
