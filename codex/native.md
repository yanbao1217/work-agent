# 开发与独立验收

父会话按 [AGENTS.md](AGENTS.md) 派工，保存实际会话 ID。只支持通用角色时，分别传入 [work](.codex/agents/work.toml) 和 [test](.codex/agents/test.toml) 的职责并说明。派发失败时说明缺项和实际结果，不能声称独立验收通过。

从请求整理目标、范围、验收标准和已给基准，不擅加性能阈值。输入取目标仓库已提交的 HEAD，依赖未提交内容时先说明。REPO、SPEC、RUN 取绝对路径，优先使用用户指定位置。默认在 `codex/tmp/<任务>_<时间戳>/` 放 `task.md`，以未创建的 `run/` 为 RUN，若位于目标仓库内则移至仓库外可写目录。

## 阶段与恢复

只由父会话从 `codex/` 顺序推进。先设置 RUN，每次运行命令时使用下列函数。

```sh
work_agent_native() { PYTHONPATH=.. python3 -m work_agent native "$@" --output "${RUN:?}"; }
```

每步读 `$RUN/progress.json`，证据路径相对 RUN。中断后先执行 `work_agent_native status` 核对现场，再按 phase 继续。摘要过期以核验结果为准。锁未释放、证据冲突或轮次不完整时停止，保留原目录，先查 `native.log`、`report.json` 与对应证据。不要删锁、改报告或重复派发。

1. 新任务运行 `work_agent_native init --repo "$REPO" --spec "$SPEC"`，按需指定 `--max-iterations` 与 `--timeout-seconds`。work 待命。
2. **prepare**。把 RUN 下 `spec`、`base/`、`acceptance/` 的绝对路径交给 test，按[验收方法](../testing/README.md)写 `acceptance/test_acceptance.py`。用标准库 unittest 从候选目录测公开接口。核对输入、基准和阈值来源后运行 `work_agent_native freeze`。
3. **work**。把规格、基线 SHA、反馈交原 work，只在 `$RUN/work` 实现与自测。交接后执行 `work_agent_native measure`，用 `runner_exit_code` 判断测试结果。
4. **review**。将 candidate SHA、review_checkout、diff、results、原始日志与理由文件路径（如 `$RUN/review-1.txt`）交原 test。失败须给出复现、预期和实际。核对 SHA 后用原结论运行 `work_agent_native decide --candidate "$SHA" --verdict "$VERDICT" --reason-file "$REASON"`。返回 work 时仅在有新证据或新修复策略且预算允许时继续。验收标准有误须记录独立依据和修订前后差异，另开 RUN 冻结重测。
5. **complete**。交付候选 SHA、工作副本、报告、逐项证据与局限。失败或到达上限时说明阻塞点。保留原仓库和基线，合并由人决定。
