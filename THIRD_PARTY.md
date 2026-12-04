# 第三方材料与来源

scripts/xhh_sdk 最初来自独立研究仓 [xiaoheihe-api-collect](https://github.com/HSJ-BanFan/xiaoheihe-api-collect)，现由本仓独立演进 Web 实现。SDK LICENSE 与 SNAPSHOT.json 保留许可证和历史来源；快照明确记录已删除的 App 模块，不把历史 Python 摘要当作运行冻结契约。App 签名、APK、Unidbg 及相关研究资产不随本 Web 工具分发。

Web QR 使用捆绑 Nayuki QR 编码器，许可证及来源见 scripts/xhh_sdk/QRCODE_LICENSE 与 QRCODE_SOURCE.json。当前 Web read catalog 只说明本仓实现的只读入口，不复用 App 历史探测成功作为 Web 实测证据。

## 官方表情目录资料

`scripts/data/native_emojis.json` 保存官方创作者网页公开资源中的表情名称、ID、字体代号、贴图地址和布局，不包含平台图片二进制。来源 JavaScript 与 CSS 的地址、观察时间和摘要在该文件的 `source` 中。`emojis refresh` 从公开官方资源重新提取目录，不执行远端 JavaScript。

部分条目附带 agent 查看官方贴图后写出的画面说明与使用建议，标记为 `annotation_status=suggested`。未标注条目只保留官方名称，不把推测当作视觉核验。图片素材的权利归相应权利人，工具按平台资源地址获取并在本地预览。

## 可选 Markdown 依赖

`post_format: "article"` 配合 `content_format: "markdown"` 时使用 [markdown-it-py](https://github.com/executablebooks/markdown-it-py) **4.2.0**，通过 `requirements-formatting.txt` 固定版本。该库以 MIT 许可证发布，本仓库不复制其源码，只作为可选运行时依赖安装。普通 `text`/`html` 正文、读取、帮助和 Web doctor 不需要它。

转换由本仓库的 `scripts/postspec.py` 调用，平台 I/O 仍由随技能提供的 SDK 完成。

## 公开规则来源

`references/platform-rules.md` 中标记为“官方指引 2026-11-15”的内容来自以下公开创作计划介绍页，抓取日期为 2026-11-15：

- <https://web.xiaoheihe.cn/bbs/creation_plan_intro?type=article>
- <https://web.xiaoheihe.cn/bbs/creation_plan_intro?type=pt_link>
- <https://web.xiaoheihe.cn/bbs/creation_plan_intro?type=hotspot>

计划上下文来自 2026-11-15 的当前编辑器元数据观察，只证明名称和上下文存在。同日观察到的正文、标题、图片数量和 `new_limit` 也只描述编辑器元数据，不是官方计划建议，也不是本技能代码强制的限制。其余格式与排版说明是按日期观察或平台决定，正文中已分别标注。它们不是平台官方承诺，也不包含个人账号、兴趣或本地路径。
