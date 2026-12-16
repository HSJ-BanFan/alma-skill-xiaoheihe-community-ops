# Web 调用参考

## 账号和运行环境

Python 3.10+，单轨 Web。源码执行 `python -I -B -X utf8 -S scripts/xhh.py`；wheel 安装后执行 `xhh`。`--protocol web` 可选，其他协议拒绝。帮助和普通 Web 操作不加载 Java 或签名资产。

全局 `--data-dir <dir>` 明确账号与本地数据目录；默认来自 `XHH_DATA_DIR` 或 `~/.xiaoheihe-tools`。SDK CLI 默认仍为 `~/.xhh_sdk`，共享时应明确传目录。`--account`、`--config`、`--env` 互斥，配置文件不会自动回退。

`account add/list/status/login/logout/remove/configure/risk-token` 管理系统安全存储。`configure` 仅接受 Web protocol_mode 和 timeout。`status --online` 只读核验 UID，失败或身份冲突不会覆盖旧会话。`login` 默认 `web-qr`，另有 creator 和旧 qr/browser Web 登录路径；无工具短信或号码核对入口。

兼容 schema 1～4：读取保留 sessions.web、session_contexts.web、身份绑定和 revision，过滤 sessions.app、旧号码观察及 signer/device 配置；不在读取时迁移文件。旧 App-only pkey 不转成 Web 凭据。明确本地变更后保存精简记录；带已核验身份的 schema 3/4 保留空 login_phones 线格式字段，便于旧 Web 消费者读取，既不恢复号码历史也不提供号码操作。

原生扫码的合法上下文、私有 PNG、预算和两次身份核验见 [Web QR](references/web-qr.md)。

## 浏览与分页

```console
xhh --account <alias> community list
xhh --account <alias> community search <query>
xhh --account <alias> topics <query> --limit 5
xhh --account <alias> hot --limit 5
xhh --account <alias> feed <topic-id> --limit 5
xhh --account <alias> post <post-id> --reader website --body-format both
xhh --account <alias> comments <post-id> --sort time_desc --limit 10
xhh --account <alias> replies <root-id> --post-id <post-id> --limit 10
xhh --account <alias> user <uid> --view profile
```

post 的 reader 仅有 auto、website、html。显式 HTML 不使用凭据；自动模式可在 Web 读取后退到公开页面。各读取使用 --requests、--seconds、--pages、--limit 与 --resume；--snapshot/--since 还涉及本地快照和身份核验。先检查 coverage.status、completion、gaps 和续页信息。Web 响应尚无确认语义的关注方向保持 unknown，不能把旧 App 字段解释成 Web 证据。

games 保留 search/recommended/similar；App-only info 和群聊命令已移除。SDK catalog/call 仅公开捆绑的 Web 只读 allowlist，历史 APK 成功记录不代表当前 Web 能力。GET 返回成功不构成无副作用证明。

`creator-stats` 的指标与预算见 [创作者分析](docs/CREATOR_ANALYTICS.md)。账号自动选择、五种精简读取及 `--raw`、`quick-reply` / `quick-comment` / `quick-draft` 的参数和幂等边界见 [Agent 快捷操作](references/agent-dx.md)。

## 内容准备、发布与回评

`preview-post <post-spec.json>` 编译本地载荷，不占操作身份、不发送。格式、封面、声明与计划字段见 [格式参考](references/formatting.md) 和 [平台规则](references/platform-rules.md)。Markdown 需要 requirements-formatting.txt；普通 text/html 不需要。

`compose <typed-spec.json> --dry-run --out <prepared.json> --preview-file <preview.html>` 支持 text、native_emoji 与图片贴纸，见 [原生表情](references/EMOJIS.md)。本地预览不证明发布后的客户端呈现。

`publish` / `send` / `comment` / `reply` 等写入必须明确授权、确认与唯一 operation-id。省略 public 仍会保存平台草稿，因此仍是线上写入。正文、图片与目标必须由调用方确定；未知发送结果停止并保留回执，读取并核对已有操作后再决定下一步。`delete-post` 只删除当前账号已发布的帖子或草稿箱中归属已核验的草稿；归属无法核验时拒绝且不回显未知上游消息。

## 互动与 Corpus

`interaction status/history/sync` 保存和查询仅元数据的互动事实；内容采集使用独立 Corpus 存储。[互动存储](docs/INTERACTION_STORAGE.md)、[互动协议](docs/INTERACTION.md) 和 [领域词汇](GLOSSARY.md) 定义职责与公开可见性边界。`corpus plan/run/status/resume` 使用 Web reader、持久配额与 checkpoint，不携带自主运营策略。

## 离线验证

参见 `.agents/skills/verify-xhh-tools/SKILL.md`。全套、portable、Web QR 与文档检查各自保留退出码。当前账号、合法设备上下文、真实认证、完整正文和公开写入均需另行实测。[浏览验证](docs/BROWSER_VERIFICATION.md) 只说明当前 Web 检查范围。
