---
name: verify-xhh-tools
description: 验证小黑盒工具的离线契约、文档、wheel／安装完整性与便携性；运行现有门禁，保存实测结果与未覆盖项。
---

# 离线验证

## Launch

1. 记录当前分支、完整 HEAD、任务基线与已有改动；保留任务前已有改动。证据、临时副本和 Python 3.10+ 虚拟环境放在仓外，安装 `requirements-test.txt` 与 `requirements-formatting.txt`。
2. 使用该解释器运行下列门禁，分别保存 stdout、stderr 与退出码。`tests/verify_portable.py` 自行隔离状态目录／环境、构建并安装产物、重跑副本测试及负向控制，无需手工重复这些探针。

```console
python -I -B -X utf8 -m unittest discover -s tests -v
python -I -B -X utf8 tests/verify_portable.py
python -I -B -X utf8 tests/verify_skill_docs.py
git diff --check
```

3. 按变更范围查 [Feature Map](features/README.md) 选择补充验证；架构决策查 [领域索引](../../../docs/agents/domain.md)。原生凭据、Web 扫码、Corpus 和媒体各有独立覆盖，不由便携检查自动证明。
4. 全部门禁退出 `0` 才算离线验证通过。失败或超时保存原始证据、诊断原因，在授权范围内修复后重跑最终版本；保持断言强度。报告变更清单、环境、命令结果、证据位置、跳过项与未测能力，交付动作遵守当前任务授权。

真实登录、发帖、评论、公开可见性与审核，未实际验证时均标为 `not_tested`。合成 fixture 不证明线上能力；Windows 跳过的 POSIX 原生检查不证明跨系统验收。
