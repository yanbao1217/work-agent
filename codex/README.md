# 在 Codex 中运行 work 和 test

从本目录启动 Codex。父会话负责派发并续用两个原生子会话。`work` 负责实现和修复，`test` 从初始版本独立准备验收，然后审查每轮固定提交和测试证据。

## 启动

需要支持项目自定义 agent 的 Codex、Python 3.9+ 和 Git。在仓库根目录执行下列命令，将 `$HOME/work-agent-runs` 作为运行产物的可写父目录。

```sh
mkdir -p "$HOME/work-agent-runs"
cd codex
codex --add-dir "$HOME/work-agent-runs"
```

桌面端可将这个 `codex/` 目录作为项目打开，在会话允许写入的位置选择运行目录。Codex 提示项目信任时，检查并信任自己认可的项目配置。角色定义位于 `.codex/agents/`，项目配置启用了多 agent 并允许同时打开两个子会话。新启动的会话会读取这些配置。[自定义 agent 与子会话管理](https://developers.openai.com/codex/subagents) · [项目信任与配置](https://developers.openai.com/codex/config-basic)

## 直接描述任务

| 对 Codex 说 | 执行方式 |
|---|---|
| 帮我修复 /path/to/product 的空输入崩溃，空输入应返回空列表。 | 父会话自动派出 work 和 test，整理规格并安排独立验收。 |
| 帮我解读这个 PR 对调用方的影响，附上 PR 链接。 | 自动选用 `pr-explain`，读取 GitHub 或 GitCode 的 PR 和代码差异。 |
| 在 owner/repo 建一个 Issue，标题是“空输入崩溃”。 | 自动选用 `repo-write`，展示目标、内容全文、精确命令和可撤性，等你确认后再写入 GitHub。 |

开发任务可直接给出目标仓库和预期行为。已有规格、运行目录、迭代上限时也可一并指定。父会话会创建缺省的规格文件和运行目录。只读提问、PR 解读和仓库元信息操作直接在父会话处理。

两个技能随目录提供，也可在输入框显式使用 `$pr-explain` 和 `$repo-write`。GitHub 公开 PR 支持匿名读取，GitCode 需配置 `GITCODE_TOKEN`，GitHub 写入需已登录且有相应权限的 `gh`。技能依赖同级 `tools/`，迁移时保留整个 `codex/`。首次使用请从本目录新开会话。[技能发现规则](https://developers.openai.com/codex/skills)

如果只需启动两个会话，输入“启动自定义 work 和 test 两个子 agent，先待命”。CLI 可用 `/subagents` 检查实际生成的子会话，后续指令由父会话路由回对应角色。两个子会话继承父会话的权限，工作副本、验收材料与审查副本由控制器分开保存。[Codex 子会话与权限](https://developers.openai.com/codex/subagents)

## 一次运行会留下什么

| 位置 | 内容 |
| --- | --- |
| `RUN/spec`、`RUN/base/` | 此次需求、验收标准以及固定的输入版本 |
| `RUN/acceptance/` | test 预先准备的用例与基准 |
| `RUN/work/` | work 的开发副本和本地候选提交 |
| `RUN/progress.json`、`RUN/native.log` | 最近一次交接摘要与逐阶段 JSONL 记录，含耗时和执行器退出码 |
| `RUN/report.json` | 当前阶段、候选 SHA、逐轮 diff、原始测试证据、审查结论和反馈的位置 |

日常派工给各阶段命令加 `--brief`，直接读取本次返回的阶段、版本及轮次目录。中断后从本目录执行 `PYTHONPATH=.. python3 -m work_agent native status --output "$RUN" --brief`，只读核对阶段、材料、版本与逐轮证据。去掉 `--brief` 可查看下一步及各证据相对路径。完整派工顺序见[开发流程](native.md)。

`test` 可参考同一份[验收设计方法与可运行反例](../testing/README.md)。

### 核对执行证据

每轮比对 candidate、`review-candidate/` 的 HEAD 和 `results.json` 中的提交号。核对退出码、超时标记、`runner.stdout` 的测量值和各条验收依据。用例通过数是 unittest 测试数，一项测试中可以包含多次断言。

常规审查在轮次目录执行 `sed -n '/^  "timed_out":/,$p' results.json`。输出是原文件片段，从超时字段到结尾，略去执行命令、工作目录及两个日志路径。逐项与简报及实际快照核对。旧记录、字段不全、格式异常、风险高或有疑点时读整个文件。控制器在判定与恢复时仍核验完整结果、命令、路径与原始证据摘要。

新运行的固定执行器只有在用例按计划全部通过时才写出 `completion.json`，记录提交号、计划数、通过数和执行器进度流摘要。控制器核对回执并比较落盘的 `runner.stderr`。当 `tests_passed` 与预期一致且 `stderr_is_progress` 为真时，test 可省去逐行读取成功进度。失败、超时、额外诊断、旧版无回执或有疑点时查原始日志。

零退出且缺少有效回执不能获批。旧 RUN 继续核对其原固定执行器。新判据适用于新 RUN。原始日志和测量始终留存。这些检查可识别意外中断和证据损坏，无法隔离具有相同系统权限的恶意程序。

### 修复后的复审

每轮都保存从基线到本次候选的 `candidate.diff` 并执行全部冻结验收。修复时，若上一候选是当前提交的祖先且两版间补丁非空、字节数更小，审查简报会给出 `delta_from`。同一个 test 已完整审过该 SHA 且保有上下文时，可优先看本轮 `delta.diff`。它覆盖两次测量之间的全部提交。核查旧反馈、上下游影响及每条验收依据。

无增量、会话更换、历史不全、涉及高风险变化或结论不确定时，读完整补丁。若增量证据缺失或损坏，保留现场并停止判定。两份补丁都要在执行测试前固定并在测试后核验。

### 从 test 到 work

test 在本轮目录写一份 UTF-8 的 `decision.json`。只含三个字段，candidate 取实际审查的完整提交号，verdict 为 `pass` 或 `fail`，reason 写具体依据。失败先给足以复现的用例、预期、实际与位置。以下是格式示意。

```json
{"candidate":"<本轮完整 SHA>","verdict":"fail","reason":"search.py 的 lower_bound(range(1024), 1023) 实测读取 1024 次，规格上限为 11 次。"}
```

父会话从 RUN 下的轮次目录取该文件，调用 `native decide --review-file`，无需转述意见。控制器检查 SHA、测量与原始证据。录入错误保留审查机会，纠正后可再次判定。只有固定测试和独立审查都通过才能交付。work 先读 `feedback.txt`，需要完整理由时查该轮 `review.json`。旧的 `--candidate`、`--verdict` 和 `--reason-file` 三参数方式仍支持纯文本理由，与新方式互斥。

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
