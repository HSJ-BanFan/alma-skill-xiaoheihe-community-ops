---
name: xiaoheihe-tools
description: 小黑盒社区读取与互动、账号收件箱、运营指标；投稿规则、复杂排版、原生表情和认证恢复按需查阅。
---

# 小黑盒工具

使用 `xhh`；未安装时用 `python -I -X utf8 "<skill>/scripts/xhh.py"`。先运行 `xhh describe` 发现入口，再用 `xhh describe --command <name>` 查询参数、JSON Schema 与账号要求；未收录入口查 `xhh <command> --help`。全局参数放在子命令前。

## 写入与证据

调用方决定内容、语气、是否互动和时间。发送前确认实际账号、精确帖子与楼层；先准备／预览，再在授权范围内使用 `--confirm`。验证码、限流或会话失效时停止当前任务并交用户处理。

重试与恢复沿用同一操作 ID。`write_uncertain`、`reserved` 或回执持久化失败可能已经发送：保持原 ID，查 `xhh operation <id>` 并到平台核对；更换 ID 不证明旧操作未发送。

`returned` 只证明获得 API 回执；`xhh verify <id>` 的读回结果、公开可见性与客户端图标渲染是不同证据。有限页面与空单页不证明完整历史；本地会话可加载不证明在线有效。

## 按需参考

- AST、分页、快照、Corpus、互动事实库与恢复：[高级工作流](references/advanced-workflows.md)。
- 手工 CLI 与账号运行环境：[命令参考](REFERENCE.md)。
- 一步互动、精简字段与幂等语义：[快捷操作](references/agent-dx.md)。
- 投稿限制、奖励、资格与审核：[平台规则](references/platform-rules.md)。
- HTML/Markdown、多图、封面与排版：[投稿格式](references/formatting.md)。
- 原生表情、图片贴纸与精确预览：[表情](references/EMOJIS.md)。
- Web 扫码、私有上下文与恢复：[扫码](references/web-qr.md)。
- 曝光／点击率、涨粉与环比：[创作者分析](docs/CREATOR_ANALYTICS.md)。
