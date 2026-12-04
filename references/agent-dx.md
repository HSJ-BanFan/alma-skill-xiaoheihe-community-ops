# Agent 快捷操作与精简视图

`quick-comment <link-id> --text "正文[cube_doge]" --dry-run` 编译官方 shortcode 为 text/native_emoji 节点，复用 compose 校验。未知方括号保持纯文本，已知但不支持该目标的表情返回校验错误。

`quick-reply <link-id> --to <comment-id> --text "正文" --confirm` 在默认评论页面定位根楼层后，复用既有 send 的身份、帖子、精确根楼层和目标校验。已读取根 ID 时提供 `--root`；分页与游标使用目标所在页的原始输入。工具不会跨页盲搜。dry-run 不联网；缺少根 ID时以目标 CID 构建临时 compose 目标并标记 `root_resolution_pending=true`，该 prepared 值仅用于预览，快捷发送重新定位根后再 compose。

`quick-draft --title "标题" --text "正文" --community <topic-id> --image <local-path> --confirm` 保存平台草稿；无公开发布开关。社区参数可重复使用，确认发送时名称须精确且唯一匹配 creator-options，离线 dry-run 须提供数字 ID。图片复用本地 sticker 导入和发送时上传校验；dry-run 允许写隔离的图片缓存，但不预留 Journal、不发送任何 HTTP。

`--preview-file` 写离线 HTML：文字保留换行，原生表情以短码显示，本地图像通过文件 URL 显示。它不证明平台布局或表情图标渲染。完整 sprite 图像预览继续使用 [表情工作流](EMOJIS.md)。

账号选择先保留显式选择器；省略选择器时，在当前数据目录选择唯一可加载会话。缺失会话或未绑定 UID 的记录不作为候选。工具不通过隐式线上探测判断过期；账号列表中的本地可加载性不等于在线有效性。零账号时支持的公开命令用内存 Web 公共上下文；已有未认证账号或多个可加载账号须明确选择。默认即 Web，兼容参数 `--protocol web` 与省略协议等价。旧 App 字段仅在历史账号库读取时忽略，不作为自动账号候选。

自动操作 ID 包含 UID、协议、类型、目标、规范化文本和帖子元数据、图片摘要。回复以帖子 ID和目标 CID 为动作身份，根楼层与分页只用于目标校验，补上 `--root` 或调整分页不会产生新 ID。重复操作永久去重，没有时间窗口；刻意重复发布同一内容须另给明确 ID。仅空白或分页不同可得到同一自动 ID，但不同 prepared fingerprint 会返回 `operation_id_conflict` 并阻止重发。目录或渲染规则变化同样须重新检查冲突，不自动换 ID。

这五个命令默认以 version 2 投影原有读结果；`--raw` 保留 version 1 和原有 data（输出安全脱敏照常执行）。精简投影发生在互动事实库采集之后，不改变私有观察的正文与关系证据。未知指标保留 null；摘要最长 280 字符，评论正文完整保留。

| 命令 | 默认保留 |
| --- | --- |
| account-info | uid、username、level、avatar_url、session_expire_at、provider_expire_at、need_refresh、post_topic_limit；coverage.identity_verified |
| inbox | items：message_id、created_at、created_at_source、created_at_unit、post、peer、incoming_comment、my_target_comment、reply_target；可识别的 unread 数字 |
| my-posts | items：id、url、title、excerpt、created_at、modify_at、communities、hashtags、metrics、image_count、cover_url |
| my-comments | items：评论 id、text、up、created_at、root_id、原帖 id/title |
| drafts | items：id、title、excerpt、created_at、modify_at、communities、hashtags |

`level` 兼容平面字段和已观察的 `account_detail.level_info.level`，合法零值保留。`provider_expire_at.value` 原样保留 `/account/restore_login.expire_at`；其 `unit` 和 `semantics` 为 `unverified`。该字段的单位、含义及它与会话 TTL 的关系未独立证实，不能当作 `session_expire_at`。后者只读取显式同名字段；`need_refresh` 也不等于在线认证失效。

`inbox.created_at` 优先使用已有 `create_at/comment_a_create_at/created_at`，缺少时解析实测的数字字符串 `timestamp`，保留零及小数。`created_at_source` 标记选中的字段，`created_at_unit=unverified`，不擅自缩放秒/毫秒。该消息时间不充当来信评论的创建时间，也不取本地收件或首次观察时间。缺失或无效时间仍为 `null`。

已授权的 `xhh --data-dir <dir> account status <alias> --online` 失败时保留安全的 `error.code`、重试/冷却标记、平台提供的 `retry_after_seconds` 和 `recovery_argv`。验证码要求停止请求并人工处理；限流先等冷却；网络错误先查网络。未核验身份保持 `session_valid=unknown`。只有解决原因并获准再读后才执行恢复 argv；命令不会自动重试、登录或改写会话库。

离线合成测试与体积结果只说明对应 fixture 的语义与体积，不证明线上延迟、会话 TTL、原生表情显示或真实写入成功。完整边界见 [高级工作流](advanced-workflows.md)。
