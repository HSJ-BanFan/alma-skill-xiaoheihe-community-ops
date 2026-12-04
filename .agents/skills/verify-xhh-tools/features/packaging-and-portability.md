# 验证打包与便携完整性

先完成 [验证 Skill](../SKILL.md) 的 Launch。运行现有 `tests/verify_portable.py`，成功条件是实际退出 `0` 且 JSON `ok: true`。它在仓外副本构建 wheel/sdist、安装 wheel、从无关 cwd 比较安装入口与源码入口，并重跑全套测试。

## 当前源码与测试映射

| 覆盖 | 权威入口或符号 | 成功证据 |
| --- | --- | --- |
| 历史来源及许可证 | `tests/verify_portable.py:verify_provenance` | 历史路径合法、摘要格式有效、LICENSE 字节与固定摘要一致；Python 历史摘要不是冻结约束 |
| 当前 wheel | `tests/test_packaging.py:build_distributions`、`verify_wheel` | 运行文件字节及集合、许可证、生成元数据、RECORD 闭合与摘要匹配 |
| 安装内容及整个环境 | `tests/test_packaging.py:install_wheel`、`verify_install` | 包文件、入口 launcher、安装 RECORD、基线文件及包外运行时闭合检查 |
| sdist 回装 | `tests/test_packaging.py` 的既有全套测试 | sdist 构建、隔离回装与当前源码一致 |
| 真实 CLI 入口等价 | `pyproject.toml`、`tests/test_packaging.py:equivalent_smoke` | 安装环境的 `xhh` 与 `scripts/xhh.py` 退出码/JSON 一致，入口绝对位置及源码字节核验，零离线状态写入 |
| 负向控制 | `tests/test_packaging.py`、`tests/test_environment_manifest.py` | 缺失/损坏文件、非法路径、重复及特殊成员、元数据/RECORD 篡改、launcher 损坏和包外运行时注入被拒绝 |

便携脚本使用 `FIXTURE_TEST_TIMEOUT_SECONDS` 给内部全套测试有界预算，当前为 900 秒，覆盖包含重复隔离安装的完整测试套件；纯 Web 收敛后规模以本次实际运行数量为准。外层 runner 要为源码复制、构建/安装及内部测试预留额外时间。超时保存错误和退出码，不能记录为通过。

需要单独定位打包失败时运行：

```console
python -I -B -X utf8 -m unittest discover -s tests -p "test_packaging.py" -v
```

完整交付仍要求全套 unittest 和原样 portable 门禁。报告保留实际数量及 Windows 跳过原因，不能把 POSIX 权限、flock、FIFO 或 Unix socket 的条件跳过当作原生验收成功。

`COPY_FOLDERS` 不包含 `.agents/`。根文档检查覆盖本 Skill 的相对链接，便携副本只检查实际复制的文档；`docs/agents` 到 Skill 的引用保持行内代码路径。

安装只使用测试创建的仓外虚拟环境。打包成功不证明真实认证、平台发布、公开可见性或全新 Web 设备初始化。
