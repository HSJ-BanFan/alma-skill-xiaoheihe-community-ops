# 小黑盒 App 扫码 Web 登录

`account login --method web-qr` 使用固定 HTTPS API 申请二维码内容，在本地生成私有 PNG。电脑不会打开浏览器。手机使用小黑盒 App 扫码并确认。此入口只完成已明确提供合法 Web 设备上下文时的流程；真实认证、服务器有效期和全新无头设备初始化仍为 **UNVERIFIED**。

## 输入与命令

使用同一账号目录和别名。新别名先通过 `account add <alias>` 创建，可用 `--identity` 绑定预期数字 UID。私有文件使用以下版本化结构。示例值仅为合成格式示例，不是合法设备或平台认可的风控资料。

```json
{
  "schema_version": 1,
  "public": {
    "device_id": "0123456789abcdef0123456789abcdef",
    "web_version": "synthetic-1",
    "x_os_type": "Mac",
    "user_agent": "synthetic-agent",
    "origin": "https://www.xiaoheihe.cn"
  },
  "risk_token": null
}
```

`device_id` 接受合法来源的 32 位小写十六进制 visitorId。`web_version` 必须来自实际 Web 上下文。工具不生成指纹或风险值，也不把文件来源标签当成平台认可。`risk_token` 可为空；其服务端必需性尚未证明。平台要求风控、验证码或 2FA 时立即停止。

`x_os_type` 必须与官方 User-Agent 分类一致，返回值为 `Windows`、`Mac`、`Android`、`iOS` 或 `ohos`，未知 User-Agent 的官方 fallback 为 `Mac`。`public` 中除 device_id 和 web_version 外的字段有默认值，可按合法上下文显式提供。

私有 JSON 必须是最多 64 KiB 的普通文件。POSIX 要求当前用户所有、权限 `0600`，拒绝符号链接。Windows 文件应由用户放在受限私有目录。缺必要上下文会在第一条网络请求前返回 `web_context_required`。

```console
xhh --data-dir <account-dir> account login <alias> --method web-qr --web-context <private-json> --timeout 180 --max-requests 128 --confirm
python -I -B -X utf8 -S <skill>/scripts/xhh.py --data-dir <account-dir> account login <alias> --method web-qr --web-context <private-json> --confirm
```

默认 PNG 路径只在本次命令期间显示，退出时清理。用 `--qr-display terminal` 显式选择终端展示。二维码内容是短期秘密，不应转发到日志或长期记录。工具只编码平台本次返回的 `qr_url`，不会请求该 URL 下载图片。

后续登录可省略 `--web-context`，复用已安全保存的同协议上下文。普通 Web 读取也会恢复该上下文。明确选择 `--protocol app` 与 `web-qr` 冲突，工具不会将 App 会话转换为 Web 会话。

## 状态与保存

`wait` 表示等待扫描，`ready` 表示已扫描、等待手机确认。`ok` 必须带合法 pkey 和一致 UID。响应中的 profile、account_detail 与已收到的同范围认证 Cookie 有冲突时拒绝候选。

原 Cookie jar 先调用 `/account/restore_login` 核验 Web UID。工具随后只用拟保存上下文及派生的官方认证 Cookie 重建 fresh opener，再次核验。候选 UID、两次核验和已有别名绑定必须一致。未知 Cookie 若导致重建核验失败，返回 `web_context_unrestorable` 并保留旧会话。

`--timeout` 是本地总期限，范围为 `(0, 3600]` 秒。`--max-requests` 是全部尝试的预算，范围为 `3..1000`，包括申请、每次轮询和两次核验。预算 3 无法完成全部核验，会停止。每条请求的 timeout 不超过剩余期限。不自动重试、重新申请或刷新挑战，拒绝所有 HTTP redirect。

未知状态或结构、网络不确定、风控、2FA、验证码、取消、期限和预算耗尽都会停止。明确带时区且已过期的日期会停止。平台 `expire` 数值的单位没有实证，工具不会猜成 TTL，也不虚构额外平台 expired 枚举。

核验后使用现有账号 revision 事务保存 `sessions.web`、`web-qr` observation 和版本化 `session_contexts.web`。上下文受同一 DPAPI、Keychain 或 SecretService 后端保护，包含公共 Web 参数和独立 Web risk。它不覆盖 App risk。额外 Cookie 白名单为空，不保存整个 jar、挑战或原始响应。App 登录保留 Web context，旧 Web 方法替换会话时清除它。

含 Web context 的账号库使用 schema 4，并兼容读取 schema 1、2、3。共享目录的旧 SDK 不支持 schema 4。显式 `XhhConfig.from_file()` 和 `save()` 同样保留 `web_context`，凭据文件继续遵守私有配置规则。

旧默认 `--method qr` 仍是微信 HTTP SSO。`browser` 仍是微信浏览器流程，`creator` 使用 Creator 页面的小黑盒扫码或页面短信，`sms` 创建 App 会话。

## SDK 与离线证据

SDK 包根导出 `WebAuthContext`、`WebPublicParams`、`WebSessionContext` 和 `WebAuthSession`。`WebAuthSession.login(expected_identity=..., on_challenge=...)` 返回 `VerifiedWebSession`，不自行写账号库。调用方在保存前执行 `check_active()`，将 `result.context` 通过 keyword-only `AccountStore.save_login(..., web_context=...)` 写入同一 revision 事务。回调负责其展示产物生命周期。

离线控制运行真实产品 HTTP 构造、CLI、SDK 与新进程恢复。安全后端与平台响应使用明确合成 fixture，禁止网络和原生凭据访问。独立 zxing 解码器只用于测试，产品不依赖它。

```console
python -I -B -X utf8 -m unittest discover -s tests -p "test_web*.py" -v
python -I -B -X utf8 tests/verify_web_qr.py
python -I -B -X utf8 tests/verify_web_qr.py --installed
```

`--installed` 要求先在隔离环境安装本仓 wheel。安装后的 console script 为 `xhh`，没有 `xhh-sdk` 安装命令。合成证据不证明平台接受签名的非浏览器分支、手机实际确认、真实风险 Cookie 需求或全新设备初始化。
