# Web 浏览验证边界

当前只有 Python Web 请求和公开 HTML reader。App native reader、games info 与 Java/Unidbg 验证已退出本仓的运行和测试面；相关研究由独立 xiaoheihe-api-collect 保留。

离线测试覆盖 Web context 恢复、Cookie/请求头、身份核验、HTML/body 解析、评论与楼中楼、预算和续读、持久化快照、去重、字段缺口、验证码与限流停止。旧双会话记录的读取测试证明 Web session/context 不变且读取不写盘。

已选 Web context 的 website 入口复用 Transport；无 context 的旧 Web/public 参数保持兼容。自动 reader 顺序是 Web 后 HTML；显式 HTML 不请求认证接口。没有正文或只有部分字段时如实返回缺口，不能虚构全文。

这些合成结果不证明当前服务器接受登录、完整正文或发布。Web 的未知关注方向保持 null。线上只读和真实写入须按本次任务授权分别验收；App 历史实测不能替代 Web 验收。

执行入口和解释输出见 [调用参考](../REFERENCE.md)。测试数量及原始日志记录在每次交付报告中，不在本页冻结旧切片计数。
