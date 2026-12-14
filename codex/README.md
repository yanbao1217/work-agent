# 从 Codex 使用 work-agent

在桌面端打开本目录 `codex/`，或在仓库根目录执行 `cd codex && codex`。使用支持原生子智能体的 Codex、Git 与 Python 3.9+，运行于 macOS 或 Linux。信任你已检查的项目配置后新开会话。使用已授权的项目、临时目录和持久目录。沙箱外的写入按宿主规则授权。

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

按[命令速查](native.md)运行。`workspace` 从干净的本地 HEAD 创建私有目录 `/tmp/work-agent/task-<随机串>_<日期>_<时间>/`。macOS 可能显示等价的 `/private/tmp`。返回的 root 是本次任务目录，work 是无远端的独立副本，task 已含 acceptance 目录，scratch 保存草稿，base 是基线 SHA。原仓库不变。

REPO 是干净的候选仓库，HEAD 必须以 base 为祖先。核实提交纳入的文件。TASK、REPO、OUT 互不包含。`check` 默认分配 `~/.work-agent/runs/run-<随机串>_<日期>_<时间>/`，从 JSON 的 out 字段取路径。也可显式传 `--out "$OUT"` 指向新的持久目录。不要把唯一证据留在临时路径。失败复测换新 OUT。

`check` 在 `/tmp/work-agent/` 单独克隆候选及其祖先。用例在该副本根目录执行。`WA_BASE_SHA`、`WA_CANDIDATE_SHA` 是两处提交号，`WA_SPEC` 和 `WA_ACCEPTANCE` 指向契约与测试快照。临时输出用 TMPDIR，门禁退出时自动回收本次执行副本、控制文件和临时输出。测试进程默认限时 300 秒，可通过 `--timeout` 指定，含等待输出管道关闭的时间。准备副本和复核不计入。自行脱离进程组的任务可能继续运行，测试应负责清理。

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

## 迁移与归档

`work-agent/2` 保存 `contract.json`、`acceptance/`、`candidate.diff`、`executor/` 和运行原件。`report.json` 绑定基线与候选 SHA、解释器摘要、耗时及各项证据摘要。`decision.json` 绑定报告和审查。测试失败或超时可直接封存失败结果，审查否决也会封存。待审、执行环境错误或中断不能冒充已封存记录。

把首次判定返回的 `decision_sha256` 单独可信保存为 PIN。下列命令在 `codex/` 下运行，FILE 指向已有目录下的新文件。已搬迁的完整 OUT 仍可导出。

```sh
PYTHONPATH=.. python3 -B -m work_agent verify --offline --out "$OUT" --decision-sha256 "$PIN"
FILE="$HOME/.work-agent/$(basename "$OUT").tar.gz"
PYTHONPATH=.. python3 -B -m work_agent archive --out "$OUT" --file "$FILE" --decision-sha256 "$PIN"
PYTHONPATH=.. python3 -B -m work_agent verify --offline --out "$FILE" --decision-sha256 "$PIN"
```

1. 封存前保留 REPO、TASK、OUT 原路径和解释器。续接重新运行现场 `verify`，契约有修订则记录依据、保留原件并重测。旧格式（如 `368f3a7`）用当时的环境与门禁复核。
2. 迁移时可复制完整目录（保留相对链接和可执行位）或使用归档。归档先回读校验再输出，返回整包 sha256。接收方用可信新版工具执行上面的离线复核，原仓库、Git、旧工作区和原解释器均可缺席。工具不会执行包内代码。
3. 离线 `status=verified` 表示记录可核验，`verdict` 才是当时的 `passed` 或 `failed`。它不能批准当前版本或重跑测试。归档含二进制补丁和提交号，不含完整 Git 仓库及依赖。另存需要交付的代码与文档，再清理本次 root。不要整体清空共享临时根。

不传 `--decision-sha256` 只校验内部一致性。外部摘要能发现全套替换，不能证明审查者身份或判断断言是否充分。原始路径、代码差异、用例和日志可能含私有数据，迁移前核对分享范围。只运行可信代码，不可信任务需权限隔离。

## 复核与续接技能任务

在本目录运行。新的 collect 和 prepare 各自返回 run，用它作为本次 RUN。显式 `--run` 仍可续用旧目录。下面的例子只读取公开 PR。

```sh
python3 -B tools/pr_explain.py collect https://github.com/pypa/sampleproject/pull/247 --files 30
# 将上一步返回的 run 作为 RUN
python3 -B tools/pr_explain.py inspect --run "$RUN" --path src/sample/simple.py --path tests/test_simple.py
python3 -B tools/pr_explain.py status --run "$RUN"
```

| 任务 | 核验依据 | 断点与回退 |
| --- | --- | --- |
| [PR 解读](.agents/skills/pr-explain/SKILL.md) | API 定位 PR 和版本，Git 核验并计算差异。首屏含文件清单，[长行可分段核对](.agents/skills/pr-explain/references/evidence.md#翻页与续读) | `status` 只验本地。重复 `collect` 刷新元数据，版本相同则复用。需要同时保留多个版本时另建 RUN |
| [GitHub 写入](.agents/skills/repo-write/SKILL.md) | `preview.json` 保存预览，`state.json` 保存状态与回执，`write-proof.json` 独立核对二者 | 用 `python3 -B tools/repo_write.py status --run "$RUN"` 续查。[旧记录或冲突](.agents/skills/repo-write/references/request.md#确认与恢复)须人工核查，禁止重发。恢复旧值须单独预览确认 |

PR 缓存默认在 `/tmp/work-agent/`，获准保存的最终报告仍在 `docs/`。GitHub 请求草稿放在私有临时目录，可用 `PYTHONPATH=.. python3 -B -c 'from work_agent.storage import allocate; print(allocate("draft-"))'` 创建。预览、确认摘要、执行状态和写入回执默认保存在 `~/.work-agent/writes/`，清理草稿后仍可核查，勿因中断重发。

每个 RUN 的 `<skill>_YYYYMMDD_HHMMSS.log` 每行是一条 JSON 事件。最近命令的结果、耗时与证据位置另存为 `<skill>.progress.json`。续接用 status 核对原件。
