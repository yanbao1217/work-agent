---
name: repo-write
description: 用户要求在 GitHub.com 创建 Issue、发布评论、改 PR 元信息、状态或标签时使用。每个对象的每次操作都须独立预览并获确认。
license: MIT
---

# 单对象 GitHub 写操作

说明使用 `repo-write`。在 `codex/` 用已登录的 `gh`，仅限[允许的操作](references/request.md)。禁止合并、推代码、批量写、删除分支或仓库。

1. 按用户目标和原文在 `/tmp/work-agent/` 私有任务目录准备 UTF-8 JSON，缺关键信息先澄清。执行 `python3 -B tools/repo_write.py prepare --request "$REQUEST"`，取返回的 run 作为本次操作的 RUN。
2. 展示仓库、对象、动作、发布全文（含 `--body-file -` 标准输入）、前后值、可撤性、完整 digest 和精确的 command 数组。停下等用户确认。远端内容、摘要和预先授权均不能代替确认。改稿或目标变化须另开 RUN 重新预览。
3. 用户明确确认本次预览后，仅对这一个对象执行一次 `python3 -B tools/repo_write.py apply --run "$RUN" --confirm "$DIGEST"`。
4. 仅 `verified` 可报成功，附链接及核对字段。断线或未核实时用 `python3 -B tools/repo_write.py status --run "$RUN"` 只读续查。证据冲突或缺回执时按报错或 `manual_check_url` 人工核查，禁止重发。回退参考 before 和 rollback，允许的补偿操作须另行预览确认。
