# work-agent

从 [codex/](codex/README.md) 目录打开 Codex，描述目标仓库和预期行为。父会话会自动派出 `work` 和 `test`。`test` 先准备验收材料，`work` 实现和修复。每轮由 [控制器](work_agent/) 固定候选提交、运行测试并保存审查结果，最终由人决定是否合并。

PR 解读和 GitHub 仓库操作由父会话按意图选择 [pr-explain](codex/.agents/skills/pr-explain/SKILL.md) 和 [repo-write](codex/.agents/skills/repo-write/SKILL.md)。使用方式见下方「仓库技能」。

**test 怎样出题？** 它先读基线和规格，明确哪些输入属于承诺范围、各项结果如何独立判定，再从边界、输入组合和可验证的性质推导测试。以最左插入点为例，把序列和目标同时加上同一个整数，插入位置必须保持不变。项目附有可复跑的生成器和六种错误实现，具体说明哪些错误能被发现，以及有限样本的覆盖范围。[用例设计与反例](testing/README.md)

## 先跑通一次

在本项目根目录执行以下命令。离线样例只需要 Python 3.9+ 和 Git，会在独立临时目录创建一个有初始提交的示例仓库。

```sh
demo_dir=$(python3 -c 'import tempfile, time; print(tempfile.mkdtemp(prefix="work-agent-", suffix=time.strftime("_%Y%m%d_%H%M%S")))')
git init -q "$demo_dir/repo"
git -C "$demo_dir/repo" -c user.name=Demo -c user.email=demo@example.invalid \
  commit --allow-empty -qm "Initialize demo"
python3 -m work_agent run --repo "$demo_dir/repo" \
  --spec examples/agent-loop/spec.md --config examples/agent-loop/config.json \
  --output "$demo_dir/result"
cat "$demo_dir/result/report.json"
```

样例使用可重复的本地脚本扮演两个角色，演示如何为有序序列实现 `lower_bound`。首轮线性查找能返回正确位置，但读取元素太多；固定执行器记录失败后，第二轮根据反馈改为二分查找。两轮共用同一套验收条件。

## 迁移到自己的项目

1. 准备一个有提交记录的本地 Git 仓库。控制器从指定仓库的 `HEAD` 创建工作副本，所以要把希望纳入基线的改动先提交。
2. 打开本项目的 `codex/`，告诉 Codex 目标仓库路径和需求。已有任务规格时可直接给出文件路径。父会话负责准备运行目录，按 [AGENTS.md](codex/AGENTS.md) 推进开发和验收。
3. 在 `report.json` 中查看候选版本、测试证据和审查结论。迁移时保留 `codex/` 和同级的 `work_agent/`，或在虚拟环境中运行 `python3 -m pip install .` 安装控制器。

### 续接原生任务

从项目根目录运行 `python3 -m work_agent native status --output "$RUN"`，核对上次的候选、测试证据和下一步。该命令针对 `native` 模式，离线 `run` 样例仍读取 report.json。证据不符时保留现场，避免沿用过期摘要或重复提交。见[阶段与恢复](codex/native.md#阶段与恢复)。

### 离线样例配置

[示例配置](examples/agent-loop/config.json) 供 `python3 -m work_agent run` 使用。

| 配置字段 | 职责 |
|---|---|
| `test_command` | 实现开始前运行一次，根据共享规格和基线准备测试及测量材料。 |
| `work_command` | 在开发副本中修改代码。后续轮次可从 `WA_FEEDBACK` 读取上一轮失败信息。 |
| `runner_command` | 在该轮固定候选上执行验收和测量。通过时退出 0，未通过时输出复现信息和实际值。 |
| `review_command` | 可选。在独立进程中结合候选差异和执行结果审查，允许否决。省略时以执行器判定为准。 |
| `max_iterations`、`timeout_seconds` | 分别限制尝试轮数和单条命令耗时。 |

以上配置适用于命令驱动的流程。原生 Codex 通过 `work-agent native` 暴露各阶段，父会话在阶段之间派工。

各命令使用参数数组启动。`{config_dir}` 在每个参数中展开为配置文件所在目录，因此把配置和适配器一起移动后仍可运行。通过环境或本机 CLI 登录提供凭据。适配器可从 `WA_SPEC`、`WA_BASE` 定位规格和基线，从 `WA_ACCEPTANCE` 定位验收材料（仅验收侧）。审查时可读取 `WA_CANDIDATE_SHA`、`WA_DIFF` 和 `WA_RESULTS`，将结论对应到具体提交和原始执行记录。

## 查看结果与接手候选

流程结束后，`report.json` 中的 `status` 为 `passed`、`failed` 或 `error`，退出码依次为 0、1、2。每一轮的记录给出提交号、差异、执行器输出和反馈文件。执行器或审查任一未通过就进入下一轮，达到轮数上限后保留最后一次的证据。环境或准备阶段出错时，先查看顶层报告中的 `error`。

先检查通过报告的 `candidate` 提交，再到目标仓库中取回它供人工审阅。以下操作只获取提交并显示相对原始基线的累计差异：

```sh
run_dir=/path/to/runs/task-001
repo_dir=/path/to/your/repo
candidate=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["candidate"])' "$run_dir/report.json")
base=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["base"])' "$run_dir/report.json")
git -C "$repo_dir" fetch "$run_dir/work" "$candidate"
git -C "$repo_dir" diff "$base" FETCH_HEAD
```

修改编排器或适配器后，在仓库根目录执行离线回归。涉及执行成本的改动另做[任务对照评估](testing/README.md#任务对照评估)。

```sh
python3 -m unittest discover -s tests -v
```

**运行边界**：角色使用不同的进程和工作目录，但拥有当前系统用户的权限。只在可信仓库中使用本地执行方式；处理不可信代码时，需要为运行环境另行配置容器或虚拟机隔离。

## 仓库技能

在 `codex/` 会话中直接描述需求，也可以用技能名指定工作流。

### PR 解析（pr-explain）

```
$pr-explain https://gitcode.com/cann/ops-nn/pull/10061 这个 PR 改了什么
$pr-explain https://github.com/{owner}/{repo}/pull/123 帮我解读这个 PR
```

也支持自然语言触发（给出 PR 链接 + 问"改了什么/对应什么功能"即可）。

### 仓库写操作（repo-write）

```
$repo-write 在 yanbao1217/work-agent 建一个 issue：标题 xxx，内容 xxx
$repo-write 给 https://github.com/{owner}/{repo}/pull/12 评论：已验证通过
$repo-write 把 {PR 链接} 的标题改成 xxx / 关闭这个 PR / 给它打上 bug 标签
```

`repo-write` 仅支持 GitHub 单对象的 Issue 创建、评论、PR 元信息、状态和已有标签。完整范围和回退条件见[请求字段](codex/.agents/skills/repo-write/references/request.md)。每次写入前须展示目标、发布内容全文、精确命令与可撤性，并获得本次预览的用户确认。读回不符或连接中断时只读复核。禁止合并、推送代码、批量写、删除分支或仓库。

### 证据与环境

- `pr-explain` 只读远端。GitHub 公开仓库可匿名读取，也支持已登录的 `gh`、`GH_TOKEN` 或 `GITHUB_TOKEN`。GitCode 需在本地配置 `GITCODE_TOKEN`。Git 拉取还需相应仓库的访问权限。
- `repo-write` 需要已登录的 `gh` 和特定操作所需的 GitHub 权限。摘要用于绑定预览，用户在会话中的明确回复提供授权。
- 同意保存时，PR 解读文档默认放在 `codex/docs/pr-explain/<平台>/<所有者>/<仓库>/<编号>/<head SHA>.md`。两项技能的状态和结构化日志默认放在 `codex/logs/<任务>_<时间戳>/`。详见[复核与续接](codex/README.md#复核与续接技能任务)和[回归验证](testing/README.md#技能回归与成本对照)。
