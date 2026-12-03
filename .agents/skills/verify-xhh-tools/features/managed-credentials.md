# 跨系统管理账号验证

修改凭据后端、配置权限或打包依赖时读取本页。运行环境与失败指导以 [账号参考](../../../../REFERENCE.md#账号和运行环境) 为准。

| 用户行为 | 实现 | 验证入口 |
| --- | --- | --- |
| 各系统管理账号选择、别名和协议会话 | `scripts/xhh_sdk/accounts.py`、`credential_store.py` | `tests/test_credentials.py` |
| 系统存储缺失、锁定、失败和畸形文档 | `credential_store.py` | 同上；macOS/Linux 后端在单元测试中模拟 |
| Keychain stdin、4096 字节边界、分块发布一致性 | `KeychainStore` | 同上；系统命令调用通过 fixture 检查 |
| POSIX 权限、符号链接与跨进程锁 | `posix_lock`、`XhhConfig.from_file/save` | `PosixCredentialTests`；Windows 明确跳过 |
| 可选 Linux 依赖、零必选依赖、安装字节一致 | `pyproject.toml` | `tests/test_packaging.py`、`tests/verify_portable.py` |
| 原生系统安全存储、installed 与 standalone 共享状态 | `account add/list/status` | `tests/verify_credentials.py`；使用真实系统 API |

按主验证 Skill 在仓外建立隔离 Python 环境，清除 `XHH_*` 与 `PYTHONPATH` 后运行全套 unittest、`verify_portable.py`、`verify_skill_docs.py`。P1-2 修改范围以任务授权为准；旧 SA-03 的八文件限制和禁止修改 SDK 不适用于已授权的凭据实现。历史 SDK 摘要按当前 `verify_portable.py` 仅检查来源形状与许可证，产物完整性按当前源码逐字节检查。

原生验收使用独立、可清理的系统用户安全存储会话。Windows 无额外 Python 依赖；macOS 使用解锁的临时默认 Keychain；Linux 明确安装 `.[credentials]` 并在同一 D-Bus 会话解锁 SecretService。CI 的 `native-credentials` job 建立这些环境，然后运行：

```console
python -I -X utf8 tests/verify_credentials.py
```

预期退出码 `0`、JSON `ok: true`、`native_vault: true`、`installed_and_standalone: true`、`concurrent_updates: 6`、`synthetic_vault_entries_removed: true`。脚本在系统 TEMP 中建立源码打包副本、真实安装环境和合成账号，核验大文档、App/Web 会话、修订号、六个并发进程和输出脱敏，最后删除合成安全存储条目与临时文件。Linux 原生安装环境明确继承已安装的可选依赖；无依赖安装由 portable 验证单独核对。错误只输出类型，凭据与原始 subprocess 错误不进入报告。

按实际 runner 的操作系统记录原生结果；一个 Windows 成功不能推导 macOS 或 Linux 成功。mock 单元测试、真实 POSIX 文件锁测试和真实系统安全存储验收分别报告。所有输入为合成数据，无平台登录、短信、网络请求或社交写入。Keychain 不确定发布及旧分块清理失败的恢复测试为模拟；真实系统的锁定和损坏情境不由上述成功 smoke 推导。

源码依据：[Apple security 交互命令上限](https://github.com/apple-oss-distributions/Security/blob/main/SecurityTool/macOS/security.c)、[Keyring 25 SecretService](https://github.com/jaraco/keyring/blob/v25.7.0/keyring/backends/SecretService.py)、[Keyring headless 文档](https://github.com/jaraco/keyring/blob/v25.7.0/README.rst)。
