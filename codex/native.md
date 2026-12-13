# 开发与独立验收

父会话按 [AGENTS.md](AGENTS.md) 派工，保存两名角色的真实会话 ID。宿主只支持通用子会话时，分别传入 [work](.codex/agents/work.toml) 和 [test](.codex/agents/test.toml) 的职责并说明替代方式。派发失败时说明已启动的角色和缺失条件，不能声称已通过独立验收。

从用户请求提取目标仓库、需求、可验证标准与已给基准。缺失的性能阈值不要自行添加。优先用用户指定的规格和路径。目标以已提交 HEAD 为准，依赖未提交改动时先说明。准备绝对路径 REPO、SPEC、RUN。默认在可写的 `codex/tmp/<任务>_<时间戳>/` 下放 `task.md`，其尚未创建的 `run/` 子目录作为 RUN。若位于目标仓库内，改用仓库外可写位置。

## 按阶段执行

只由父会话从 `codex/` 顺序推进。恢复时先读 `$RUN/report.json` 的 phase、candidate 和最后一轮记录，沿用原 RUN 和会话。以下 `work_agent_native` 是命令缩写。

```sh
work_agent_native() { PYTHONPATH=.. python3 -m work_agent native "$@"; }
```

1. 新任务运行 `work_agent_native init --repo "$REPO" --spec "$SPEC" --output "$RUN"`，按需设置 `--max-iterations` 和 `--timeout-seconds`。work 先待命。
2. **prepare**。把 `$RUN/spec`、`base/` 和 `acceptance/` 的绝对路径交给 test，按[验收方法](../testing/README.md)编写 `acceptance/test_acceptance.py`。用标准库 unittest 从当前候选工作目录调用公开接口，固定输入与基准，说明覆盖和阈值来源。核对材料后执行 `work_agent_native freeze --output "$RUN"`。
3. **work**。将规格、基线 SHA、本轮反馈交给原 work，只在 `$RUN/work` 实现和自测。交接后运行 `work_agent_native measure --output "$RUN"`，固定候选、diff、执行结果和干净审查副本。命令成功只表示完成测量，测试结论看 results。
4. **review**。将本轮 candidate SHA、review_checkout、diff、results、原始日志和独立理由文件路径（如 `$RUN/review-1.txt`）交给原 test。要求针对该版本给出 pass 或 fail，失败时列出复现、预期与实际。核对 SHA 后按 test 的原结论运行 `work_agent_native decide --output "$RUN" --candidate "$SHA" --verdict "$VERDICT" --reason-file "$REASON"`，若返回 work，将 feedback 交还原角色。
5. **complete**。交付候选 SHA、工作副本、报告、逐项证据与剩余限制。失败或到达上限时报告阻塞点。保留原仓库和基线，合并由人决定。
