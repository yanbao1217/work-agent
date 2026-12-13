# 开发与独立验收

按 [AGENTS.md](AGENTS.md) 分别派工并保存会话 ID。仅有通用角色时传入 [work](.codex/agents/work.toml) 和 [test](.codex/agents/test.toml) 各自的职责并说明。派发失败须如实报告缺项。

规格写目标、范围、验收与已给基准，不擅加阈值。输入为目标仓库已提交的 HEAD，依赖未提交内容时先说明。REPO、SPEC、RUN 用绝对路径，优先遵从用户指定。默认用 `codex/tmp/<任务>_<时间戳>/task.md` 和同级未创建的 `run/`。RUN 必须在目标仓库外。

## 阶段与恢复

仅父会话从 `codex/` 顺序执行。设置 RUN 后定义函数。

```sh
work_agent_native() { PYTHONPATH=.. python3 -m work_agent native "$@" --output "${RUN:?}" --brief; }
```

按 phase 派工。宿主支持时以独立上下文启动，只给职责、RUN 和必要约束。复用原会话，仅传变化。round 是 RUN 下的轮次目录。中断先用 `work_agent_native status` 核验。遇锁或证据异常停止，保留现场，查 native.log、report.json 和原件。勿删锁、改报告或重复派发。

1. `work_agent_native init --repo "$REPO" --spec "$SPEC"`，可选 `--max-iterations`、`--timeout-seconds`。
2. **prepare**。test 写 acceptance/test_acceptance.py，用 unittest 测候选公开接口。按需查[设计表](../testing/README.md#把合同转成可执行的问题)，示例与评估另读。核对用例与基准来源后 `work_agent_native freeze`。
3. **work**。首轮传 base，修复传 candidate 和 round，读该轮 feedback.txt。work 只在 work/ 实现自测。交接后 `work_agent_native measure`，核对 runner_exit_code 和 timed_out。
4. **review**。简报交原 test，审查该轮 review-candidate/、补丁与[执行证据](README.md#核对执行证据)。令 ROUND 取 round，执行 `work_agent_native decide --review-file "$RUN/$ROUND/decision.json"`。录入有误请 test 更正，勿代改。重试须有预算及新证据或策略。验收有误须保留原证据、独立依据和修订记录，另开 RUN 冻结重测。
5. **complete**。按 status 交付版本、工作副本、报告、逐项证据及局限。失败时说明阻塞点。保留原仓库和基线，合并由人决定。
