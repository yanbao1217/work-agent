# work-agent

在 [codex/](codex/README.md) 打开 Codex，描述目标、验收要求和不能违反的约束。原生 Agent 自主完成开发，交付前用独立测试和审查核对实际版本。

```mermaid
flowchart LR
    C["任务契约"] --> W["原生 work<br/>自主实现与自测"]
    C --> T["原生 test<br/>独立设计验收"]
    W -->|"候选提交"| G["check<br/>隔离执行并保存证据"]
    T -->|"验收用例"| G
    G -->|"待审证据"| T
    G --> V["verify<br/>复核版本、证据与审查"]
    T -->|"逐项判定"| V
    V -->|"通过"| D["允许交付该提交"]
    G -->|"测试失败"| F["保留证据，反馈原因"]
    V -->|"否决或漂移"| F
    V -->|"封存判定"| A["持久证据目录"]
    G -->|"测试失败并封存"| A
    A --> H["只读复核与归档"]
```

## 三个边界

- **任务契约**写目标、基线提交、验收条件和硬约束。只记录有依据的要求。实现方案默认由执行者选择。[契约示例](examples/lower_bound/contract.json)
- **自主执行**由原生 Agent 决定如何探索、分工、调试和修复。work 负责候选，test 独立准备可执行的验收及审查证据。两方可以并行，门禁不会派工、修改源码或自动重试。
- **验收门禁**只对可信本地 Git 仓库中的明确提交作判定。测试成功只能送审。独立判定须与测量和契约逐项对应，复核通过才允许交付。合并由人决定。

## 使用

在 Codex 中可直接说“帮我修复这个仓库的重复计费问题。相同请求重复提交只能扣款一次，原有接口必须兼容”。已有契约或验收用例时给出路径。工作区配置见 [Codex 入口](codex/README.md)，命令行只需 Python 3.9+ 和 Git。

在本项目根目录运行。下列变量使用前一步输出的 JSON 字段。已有独立的候选仓库和任务目录时可以跳过第一步。

```sh
python3 -B -m work_agent workspace --repo "$SOURCE"
# 把 work 作为 REPO，task 作为 TASK。在副本内固定提交，独立写好契约与验收。
python3 -B -m work_agent check --repo "$REPO" --task "$TASK"
# 把 out 作为 OUT。状态为 review 时，test 核对证据并写 "$OUT/review.json"。
python3 -B -m work_agent verify --out "$OUT"
```

| 目录 | 用途 | 何时可清理 |
| --- | --- | --- |
| `/tmp/work-agent/` | 每次任务的代码副本、契约草稿、验收用例与临时数据。门禁自动回收自己的执行副本 | 现场复核完成，已保存代码、交付物和封存证据后，清理本次任务目录 |
| `~/.work-agent/runs/<id>/` | 每次测量独立保存版本、补丁、契约、测试、执行器、原始输出和判定 | 保留原件，或验证迁移副本后按需归档 |

清理后可用 `python3 -B -m work_agent verify --offline --out "$OUT"` 复核历史目录或归档。只有现场 `verify` 返回 `passed` 才允许交付。历史复核不依赖原仓库和临时文件，也不会批准当前代码。

[门禁格式](codex/README.md#验收门禁) · [迁移、归档与信任边界](codex/README.md#迁移与归档) · [独立验收设计与反例](testing/README.md)

离线体验可运行 `python3 -B -m unittest discover -s tests -p test_gate.py -v`。其中的最左插入点任务使用同一份契约和测试，先拦截需要 1,024 次读取的线性扫描，再核实达到 10 次读取的实现。测试夹具里的模拟审查只供回归使用。全量回归用 `python3 -B -m unittest discover -s tests -v`。

## 从旧版迁移

仍支持 `check --out "$OUT"` 指定新目录。旧门禁（如 `368f3a7`）依赖原路径和候选副本，请保留旧现场并用匹配版本复核。需要可迁移证据时用新版重新测量和审查。

新版本移除了 `run` 命令配置和 `native init/freeze/measure/decide/status` 阶段协议。没有后台调度或旧报告自动转换。新任务把原规格中的验收标准和硬约束逐项写入契约，复用经检查的独立用例，重新测量和审查。

旧任务请保留原运行目录和对应版本的控制器环境。旧原生流程可在创建该任务的安装路径、解释器和版本下用 `python3 -B -m work_agent native status --output "$RUN"` 复核。升级前最后一个版本是 `ae25470`，更早的任务按各自记录匹配。旧命令模式只读原始报告。无法复原时保留原证据并用新门禁重测。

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
- 同意保存时，PR 解读文档默认放在 `codex/docs/pr-explain/<平台>/<所有者>/<仓库>/<编号>/<head SHA>.md`。PR 缓存默认放在 `/tmp/work-agent/`，写操作的预览与回执保存在 `~/.work-agent/writes/`。详见[复核与续接](codex/README.md#复核与续接技能任务)和[回归验证](testing/README.md#技能回归与成本对照)。
