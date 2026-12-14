# 从 Codex 使用 work-agent

在桌面端打开本目录 `codex/`，或在仓库根目录执行 `cd codex && codex`。使用支持原生子智能体的 Codex、Git 与 Python 3.9+。信任你已检查的项目配置后新开会话。目标仓库与临时目录须在授权范围内。跨项目时可用 `codex --add-dir "$HOME/work-agent-runs"` 添加已建好的运行目录。

开发任务会派出 [work](.codex/agents/work.toml) 和 [test](.codex/agents/test.toml)。work 选择实现方式，test 根据契约和基线独立出题，二者可并行。只读提问、PR 解读和 GitHub 元信息操作直接由父会话按[入口规则](AGENTS.md)处理。迁移时保留本目录和同级 `work_agent/`。

## 任务契约

把用户要的结果、阈值来源和不可违反的边界写入外部 `TASK/contract.json`，如[最左插入点示例](../examples/lower_bound/contract.json)。任务资料中不放凭据。

| 字段 | 含义 |
| --- | --- |
| goal | 一句话说明交付物及可观察行为 |
| base | 开始时用 `git -C "$REPO" rev-parse HEAD` 确认的完整基线提交号 |
| acceptance | 至少一条验收要求，每条用唯一 ID 对应非空文本 |
| constraints | 必须遵守的边界，格式相同。没有时写 `{}` |

ID 在两组之间不能重名。只有用户明确限定实现方法时才把它作为约束。独立用例放到 `TASK/acceptance/test_acceptance.py`，使用标准库 unittest，可带本地数据夹具。[验收设计表](../testing/README.md#把合同转成可执行的问题)

## 验收门禁

按[命令速查](native.md)运行。REPO 是干净的本地 Git 仓库。候选 HEAD 必须以 base 为祖先。需要保护原项目或尚未获准提交时，在外部独立副本做候选提交，核实纳入的文件。不要把提交前的改动当成已经测过。TASK、REPO、OUT 互不包含，每次测量使用新的 OUT。

`check` 只克隆候选所在的单条分支，保留其祖先历史，不依赖其他分支。用例的当前目录是候选根目录，`WA_BASE_SHA`、`WA_CANDIDATE_SHA` 是两处提交号，`WA_SPEC` 和 `WA_ACCEPTANCE` 指向契约与测试快照。测试进程默认限时 300 秒，可通过 `--timeout` 指定。在 macOS 和 Linux 上，该预算也覆盖等待输出管道关闭的时间。准备副本和复核不计入。自行脱离进程组的任务可能继续运行，测试应负责清理。

测试方法用断言表达预期，返回 `None`。异步用例用 `unittest.IsolatedAsyncioTestCase` 和 `asyncSetUp`、`asyncTearDown`。普通初始化和清理函数必须同步执行。跨语言检查可由 unittest 启动，断言退出状态和真实输出。每项测试使用稳定且可区分的 ID。

执行器隔离字节码缓存。继承环境的 Python 子进程禁写缓存，快照含 `.pyc` 或外部指定了缓存路径时，另用本次测量的独立目录读取。单独使用 `-B` 仍可能读到旧缓存。子进程若使用 `-I`、`-E`、清空环境或自行生成缓存，应显式传入 `-X pycache_prefix=<本次独立目录>` 或自行核实实际执行的源码。

- 先读 OUT 的 `report.json` 和 `completion.json`（若有）。非空计划的计划数、启动数、完成数、通过数必须一致，`plan_matched` 表示发现的用例 ID 及各自次数与成功记录一致。同一方法内的子测试不单独计数。
- 用 `runner.stdout` 查测量值，`runner.stderr` 查诊断、失败和跳过原因。需要核对启动顺序或定位中断时再读 `runner.tests`，其中每行记录一次启动的用例 ID。三份记录都参与成功报告的摘要校验。保留失败现场，修复后用新目录复测。
- 只有退出 0 且状态为 `review` 才可送审。test 比对候选 SHA、`candidate.diff` 与原始证据，逐项核查反例、性能和代码约束。门禁不能自动判断断言是否足够，或识别两个同名 ID 背后的不同业务场景。

test 将结果写入 `OUT/review.json`。下例仅示意字段，须填写实际核对的 SHA、报告文件的 SHA-256 及证据。无法证明的条目写明缺口，verdict 取 `fail`。

```json
{
  "candidate": "<候选提交完整 SHA>",
  "report_sha256": "<check 返回的报告摘要>",
  "verdict": "pass",
  "evidence": {
    "position": "runner.stdout 记录 392 个独立期望、两组各 392 个变换检查和 63 个边界检查。",
    "reads": "runner.stdout 显示 10 次读取，上限为 11。",
    "scope": "test_scope 核对两次提交，只改了 search.py，与 candidate.diff 一致。"
  }
}
```

`verify` 先拒绝缺失、过期或条款不全的审查，再复核提交、契约与用例、执行器、回执和证据摘要。首份有效判定保存在 `decision.json`，重复执行会重新核验。只有退出 0 且 `status` 为 `passed` 才可交付对应提交。交付时附版本、证据目录和局限。这不授予合并或推送权限。

旧版证据不补写新字段。缺少 `runner.tests` 或 `plan_matched` 的历史报告请用当时的门禁和环境复核，例如 `b653b3c`。升级门禁后为当前交付重新测量、审查。

续接时保留原路径和解释器，对既有 OUT 重新运行 verify，不能只看历史判定。契约确需修订时记录依据并保留原件，在新目录重测。原生会话负责独立审查者的身份与证据含义。门禁只验证结构、版本和一致性，无法抵御同权限恶意代码或伪造的全套材料。只运行可信代码，不可信任务应使用有权限隔离的执行环境。

## 复核与续接技能任务

在本目录运行，使用 Python 3.9+ 和支持文件锁的 macOS 或 Linux。每项任务分配独立的 RUN，工具会创建目录。下面的例子只读取公开 PR。

```sh
RUN="logs/pr-explain_$(date +%Y%m%d_%H%M%S)"
python3 tools/pr_explain.py collect https://github.com/pypa/sampleproject/pull/247 --run "$RUN" --files 30
python3 tools/pr_explain.py inspect --run "$RUN" --path src/sample/simple.py --path tests/test_simple.py
python3 tools/pr_explain.py status --run "$RUN"
```

| 任务 | 核验依据 | 断点与回退 |
| --- | --- | --- |
| [PR 解读](.agents/skills/pr-explain/SKILL.md) | API 定位 PR 和版本，Git 核验并计算差异。首屏含文件清单，[长行可分段核对](.agents/skills/pr-explain/references/evidence.md#翻页与续读) | `status` 只验本地。重复 `collect` 刷新元数据，版本相同则复用。需要同时保留多个版本时另建 RUN |
| [GitHub 写入](.agents/skills/repo-write/SKILL.md) | `preview.json` 保存预览，`state.json` 保存状态与回执，`write-proof.json` 独立核对二者 | 用 `python3 tools/repo_write.py status --run "$RUN"` 续查。[旧记录或冲突](.agents/skills/repo-write/references/request.md#确认与恢复)须人工核查，禁止重发。恢复旧值须单独预览确认 |

每个 RUN 的 `<skill>_YYYYMMDD_HHMMSS.log` 每行是一条 JSON 事件。最近命令的结果、耗时与证据位置另存为 `<skill>.progress.json`。简报记录最后完成的命令，中断后用 status 核对原始状态。预览和 Git 对象可能包含私有内容，保留在受控的本地目录。默认的 `logs/`、`tmp/`、`docs/` 已被 Git 忽略。
