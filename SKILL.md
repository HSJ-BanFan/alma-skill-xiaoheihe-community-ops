---
name: xiaoheihe-tools
description: 浏览或操作小黑盒社区时使用：公开热榜、信息流、正文与评论，账号收件箱和运营指标，内联原生表情快捷回评与草稿；投稿规则、图片封面、复杂排版和认证恢复按需读取参考文档。
---

# 小黑盒工具速查

使用已安装的 `xhh`，或将下表中的 `xhh` 替换为 `python -I -X utf8 "<skill>/scripts/xhh.py"`（Python 3.10+）。

| 任务 | 单行命令 |
| --- | --- |
| 热榜 | `xhh hot --limit 5` |
| 社区信息流 | `xhh feed <topic-id> --limit 5` |
| 读原帖 | `xhh post <link-id>` |
| 读评论 | `xhh comments <link-id> --limit 20` |
| 看收件箱 | `xhh inbox --limit 5` |
| 自己的帖子指标 | `xhh my-posts --limit 5` |
| 创作者数据分析 | `xhh creator-stats --days 7` |
| 看草稿 | `xhh drafts --limit 5` |
| 带表情回评 | `xhh quick-reply <link-id> --to <comment-id> --root <root-id> --text "真实[cube_捂脸哭]" --confirm` |
| 一级评论 | `xhh quick-comment <link-id> --text "谢谢分享[cube_doge]" --confirm` |
| 草稿与预览 | `xhh quick-draft --title "标题" --text "正文" --community <topic-id> --preview-file draft.html --dry-run` |

`quick-* --dry-run` 只在本地准备；`quick-draft --confirm` 才保存平台草稿。局部 HTML 预览展示文字、表情短码与本地图片，不下载表情图片。`--image <path>` 可重复添加。

## 账号与输出

Web 是唯一协议，默认无需 `--protocol`；可选 `--protocol web` 保持兼容。全局 `--data-dir`、`--account`、`--config`、`--env`、`--protocol` 放在子命令前。状态目录优先级为 `--data-dir`、`XHH_DATA_DIR`、`~/.xiaoheihe-tools`。
省略账号选择器时，唯一可加载会话账号自动选中，响应 `meta.account_selected.auto_selected=true`。这是本地会话证据；在线有效性仍需实际核验。
受保护命令有零个或多个有效账号时返回可选别名；用 `xhh account list`、`xhh --account <alias> account-info` 选择。工具只查当前数据目录。
已有 schema 1～4 的 Web 会话与 Web context 可直接复用，读取不改写旧库；兼容读取忽略旧 App 凭据、号码和签名器设置。空目录的公开 Web 读取自动使用内存公共上下文；`emojis list/search/get` 始终离线。显式选择器保持原有约束。
`account-info`、`inbox`、`my-posts`、`my-comments`、`drafts` 默认 `version: 2` 精简视图；加 `--raw` 返回原有未投影响应（仍进行凭据脱敏）。
收件箱的 `reply_target` 给出帖子 ID 和目标 CID；`incoming_comment.root_id` 已知时传 `--root`，未知时确认发送会读取所选页面定位根楼层。
`quick-reply` 接受 `--page/--limit/--sort/--cursor`；超出所选页面的目标须提供读评论所得根 ID 与分页参数。
内联 `[cube_名称]` 按官方目录精确解析；未知方括号保留原文。复杂内容使用 `compose`；命令与 JSON Schema 可用 `describe --command <name>` 查阅。

## 写入安全

调用方决定内容、语气、是否互动和时间；发送前确认实际账号、精确帖子与楼层。`--confirm` 为必要授权，验证码、限流或会话失效时停止当前任务并交用户处理。
快捷命令自动按账号、内容、目标与图片摘要派生操作 ID；相同操作永久复用 Journal。也可指定 `--operation-id`，重试和恢复始终沿用同一 ID。
`write_uncertain`、`reserved` 或回执持久化失败可能已经发送；保持原 ID并查 `xhh operation <id>`，到平台核对。更换 ID不能证明旧操作未发送。
`returned` 只证明获得 API 回执；`xhh verify <id>` 可读回核对，公开可见性和客户端图标渲染仍是独立证据。有限页面与空单页不证明完整历史。

## 按需参考

- 复杂 AST、分页、快照、Corpus、互动事实库和恢复：[高级工作流](references/advanced-workflows.md)。
- 手工 CLI 参数与账号运行环境：[完整命令参考](REFERENCE.md)。
- 一步互动、精简字段和幂等语义：[Agent 快捷操作](references/agent-dx.md)。
- 投稿限制、奖励、计划资格与审核：[平台规则](references/platform-rules.md)。
- HTML/Markdown、多图、封面与排版：[投稿格式](references/formatting.md)。
- 官方原生表情、图片贴纸与精确预览：[表情](references/EMOJIS.md)。
- 原生 Web 扫码、私有上下文与恢复：[Web 扫码](references/web-qr.md)。
- 曝光/点击率、涨粉趋势与环比：[创作者中心分析](docs/CREATOR_ANALYTICS.md)。
