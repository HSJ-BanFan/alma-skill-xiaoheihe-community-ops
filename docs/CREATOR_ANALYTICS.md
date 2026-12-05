# 创作者数据分析

`creator-stats` 通过已有 Web 签名和 `restore_login` 身份核验链路读取自己账号的数据，不保存会话、不创建本地快照、不执行平台写操作。默认输出精简的 `version: 2` JSON，缺失指标为 `null`。

```console
xhh --account <alias> creator-stats --days 7 --limit 5
xhh --account <alias> creator-stats --link-id <own-post-id> --days 30
xhh --account <alias> creator-stats --limit 1 --raw
xhh describe --command creator-stats
```

命令默认选择 Web 会话。`--days` 为 1..90，`--limit` 为 1..7；一次调用最多 10 个 GET，无自动重试。`--link-id` 只分析创作者列表返回的最近 100 项中的自己稿件，找不到时明确报错，避免把其他账号稿件混入复盘。它不会穷尽历史。`--raw` 附加平台原始结构，但移除身份字段、Cookie、Token、联系方式及会话值；不会包含 restore_login 的原始响应。

## 已定位并实测的接口

2026-12-04 官方 Creator SPA 的入口 `index-JIJgZbJG.js`，首页 `index-D3RJyVvf.js`，内容管理 `index-CRorxyX5.js`，列表封装 `index-bX2WrEJk.js`，单稿分析 `index-DG3GNU0t.js` 定义了下列契约。资源位于 `https://static.max-c.com/static/heybox/webapp/@heybox-spa/creator/app/`，公开入口为 [官方创作者中心](https://creator.xiaoheihe.cn/creator)。

| GET 路由 | 业务参数 | 已观察的响应结构 |
| --- | --- | --- |
| `/account/restore_login` | 无 | `result.account_detail.userid`，用于核验当前会话 |
| `/bbs/app/author/concept/article/list` | `article_type=all`, **`artilce_state=all`**, `sort_filter=create_at`, `offset=0`, `limit` | `result.articles`，含 `link_id`, `create_at`, `click`, `award`, `comment`, `new_follow` |
| `/bbs/app/author/concept/article/data` | `link_id` | `result.article`、`result.data_trends` |
| `/bbs/app/profile/user/link/list` | 当前会话 `userid`, `offset=0`, `limit` | 顶层 `post_links`、`user`；与 `my-posts` 相同接口 |

`artilce_state` 是官方前端的实际拼写。`--days` 是本地趋势切片，不会作为未证实的服务器参数传递。账号查询共用 Transport 的 Web 通道、签名与受保护 Cookie，不增加签名器或外部依赖。

已在一个已有 Web 账号及其返回的一篇稿件上确认以上路由成功；证据只记录字段结构与脱敏断言。权限拒绝、空账号和大样本由离线合成响应覆盖，未证明真实未开通账号的状态码或跨等级权限。

## 指标与范围

`account_totals` 是 `user` 返回的当前粉丝、关注、累计获赞和获收藏数。其余曝光、浏览、评论和充电总量属于 `sample_totals`，仅汇总本次返回并分析的稿件，`coverage.metric_posts` 表示每项指标覆盖的稿件数；无法取得的字段不会推定为零。没有封装未发现的账号整体曝光、整体 CTR 或全账号粉丝历史接口。

单稿 `metrics` 优先读取 `article.statistic_data.<field>.total`，曝光读取 `article.exposure_count`；缺少详情时使用已观察的列表和 my-posts 计数。映射为 `impressions=exposure_count`、`views=click`、`likes=award`、`comments=comment`、`shares=share`、`favourites=favour`、`batteries=battery`、`net_followers=new_follow`。充电量保持服务器单位，不当作人数。排行按本次近期样本的累计浏览量降序，`--days` 不筛选稿件发布日期。

每项 `metric_sources` 记录实际选中的路由、字段路径、`provider_value` 和 `availability=observed/missing/invalid`。显式 `0` 属于已观察值；字段缺失保持未知，权限回退不会伪造曝光。详情 `statistics.views` 也保留 `link.click`，其 `statistics_provenance.views` 标记原路由、值、可用性和口径未核验。热榜与详情的同名 click 不保证可比较；详情为零不能证明其他路由的阅读量为零。本次只澄清来源，不推定平台的占位值或去重规则。

`rates` 使用小数比例：`view_through_rate = views / impressions`，这是浏览/曝光的计算比值，未证实为平台去重点击率；`interaction_rate = (likes + comments + shares + favourites) / views`，不含充电。缺少任何必要分量或分母为零时返回 `null`。`platform_rates` 单独保留平台百分数字段转换的比例，不将两者混同。

`platform_rate_values` 同时保留平台百分数原值，例如 `"0.5 %"`，不以本地 `share/views` 重算它。默认 `metric_notes` 提醒浏览/曝光的比值可能超过 1，并且回退字段可能来自不同路由；不把这个比值命名为已验证的平台 unique CTR。

`period_comparison` 对所选稿件的 `data_trends` 按上海时区最近 N 个完整自然日与前 N 天切片；今天不计入对比。提供已返回每日值的汇总、差值、相对变化、观测日数和稿件净增粉丝趋势。`net_followers` 可为负数；实测满足 `new_follow = follow - lost_follow`。服务器趋势可能截断，部分趋势之和不等于生命周期总数，缺失日期保持未知，不补零，不宣称对比完整或为账号全量粉丝走势。趋势中没有曝光字段，周期曝光与 CTR 保持未知。

两期各有 `completeness`：`dates` 只有在每篇样本稿件的 N 个请求日期都有返回行时才为 `complete`，并提供 `expected_days/expected_post_days`、缺失日期与稿件日期数。每项指标单独报告观测数、`missing_values`（已有行中字段缺失）和包含缺页的 `missing_post_days`。新稿件的未返回日期也不会按零补齐。`change_completeness` 标记该指标两期是否完整；旧 `totals/delta/relative_change` 仍是观测值计算。

默认 `warnings` 直观说明不完整期。例如前期只观测 13/30 天时，保留观测和及其相对变化，同时提示它不是完整周期增长估计；不能把该数值解释成完整 30 天环比。日期齐全但某项字段缺失仍会提示该指标，日期完整也不使缺失的周期曝光变为零。

接口返回成功空列表时 `status=empty`，不能据此断言没有创作者权限。创作者接口普通 API 拒绝时保留可读的 my-posts 或列表指标，`status=partial` 并报告对应来源拒绝；原因明确为 `creator_access_or_api_rejected`，不猜测等级要求。过期会话、验证码、限流或网络错误立即终止，不继续探测。畸形结构和身份不一致报错。

## 离线验证

[测试模块](../tests/test_creator_analytics.py) 拦截网络，核对 GET 路由、Web 签名参数、真实拼写、计数与比例、时间窗口、缺失值、权限拒绝降级、身份核验、空数据、原始结构脱敏和十请求上限。

```console
python -I -B -X utf8 -m unittest discover -s tests -p test_creator_analytics.py -v
python -I -B -X utf8 -m unittest discover -s tests -v
python -I -B -X utf8 tests/verify_skill_docs.py
```
