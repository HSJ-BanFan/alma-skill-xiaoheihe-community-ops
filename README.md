# 小黑盒 Python Web 工具

本仓提供社区发现、信息流、正文/评论读取、本地内容准备、受保护账号、预算与续读，以及显式确认的发帖回评。Web 是唯一请求协议，签名由捆绑 Python 实现；不需要 Java、APK、Unidbg 或外部签名资产。

Python 3.10+，源码入口无需安装：

```console
python -I -B -X utf8 -S scripts/xhh.py --help
python -I -B -X utf8 -S scripts/xhh.py doctor --offline
python -I -B -X utf8 -S scripts/xhh.py describe
```

也可在自己的虚拟环境安装本仓 wheel，使用 `xhh`。Markdown 与本地图片预览分别使用可选 formatting/media 依赖。默认即 Web，`--protocol web` 仅为兼容可选参数。

账号目录须明确选择；原生扫码需要合法 Web 设备上下文：

```console
xhh --data-dir <account-dir> account list
xhh --data-dir <account-dir> account add <alias>
xhh --data-dir <account-dir> account login <alias> --method web-qr --web-context <private-json> --confirm
xhh --data-dir <account-dir> account status <alias> --online
```

主人在手机上扫描并确认。旧 schema 1～4 的 Web 会话与上下文可以直接读取，读取不写盘；旧 App 会话、号码记录和签名器设置被忽略。只有 App 凭据的旧别名需要建立 Web 登录，工具不会转换凭据。详情见 [调用参考](REFERENCE.md) 与 [扫码参考](references/web-qr.md)。

公开采集提供有界结果与续读；`ok=true` 不代表全文或完整历史。正文可能要求验证码或缺失，遇到风控应停止并由主人完成官方交互验证。`compose` 与 `preview-post` 只做本地准备；真正写入需要目标、确认和操作身份。

```console
xhh --data-dir <account-dir> --account <alias> community list
xhh --data-dir <account-dir> --account <alias> feed <topic-id> --limit 5
xhh --data-dir <account-dir> --account <alias> post <post-id> --reader website
xhh --data-dir <account-dir> --account <alias> comments <post-id> --limit 10
xhh --data-dir <local-dir> compose <typed-spec.json> --dry-run --out <prepared.json> --preview-file <preview.html>
```

`creator-stats` 读取当前 Web 账号的创作者指标，口径见 [创作者数据分析](docs/CREATOR_ANALYTICS.md)。`quick-reply`、`quick-comment` 和 `quick-draft` 提供内联表情与稳定操作 ID；五种账号读取默认返回精简视图，可用 `--raw` 查看未投影响应。省略选择器时自动选择当前目录唯一可加载的 Web 账号，零账号时支持公开读取；详情见 [Agent 快捷操作](references/agent-dx.md)。

离线验证，以下四项均由 CI 的跨平台测试矩阵执行：

```console
python -I -B -X utf8 -m unittest discover -s tests -v
python -I -B -X utf8 tests/verify_portable.py
python -I -B -X utf8 tests/verify_web_qr.py
python -I -B -X utf8 tests/verify_skill_docs.py
```

全套与构建测试在仓外临时目录运行。`.agents/skills/verify-xhh-tools/SKILL.md` 说明隔离步骤和边界。App 逆向与 Unidbg 研究由独立 [xiaoheihe-api-collect](https://github.com/HSJ-BanFan/xiaoheihe-api-collect) 保留，本仓不再提供 App 协议。源码与素材归属见 [THIRD_PARTY.md](THIRD_PARTY.md)。
