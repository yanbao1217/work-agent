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

两个技能随目录提供，也可在输入框显式使用 `$pr-explain` 和 `$repo-write`。GitHub 公开 PR 支持匿名读取，GitCode 需配置 `GITCODE_TOKEN`，GitHub 写入需已登录且有相应权限的 `gh`。技能在本目录的 `docs/`、`logs/`、`tmp/` 下按需保存报告、日志和临时文件。首次使用请从本目录新开会话。[技能发现规则](https://developers.openai.com/codex/skills)

如果只需启动两个会话，输入“启动自定义 work 和 test 两个子 agent，先待命”。CLI 可用 `/subagents` 检查实际生成的子会话，后续指令由父会话路由回对应角色。两个子会话继承父会话的权限，工作副本、验收材料与审查副本由控制器分开保存。[Codex 子会话与权限](https://developers.openai.com/codex/subagents)

## 一次运行会留下什么

| 位置 | 内容 |
| --- | --- |
| `RUN/spec`、`RUN/base/` | 此次需求、验收标准以及固定的输入版本 |
| `RUN/acceptance/` | test 预先准备的用例与基准 |
| `RUN/work/` | work 的开发副本和本地候选提交 |
| `RUN/report.json` | 当前阶段、候选 SHA、逐轮 diff、原始测试证据、审查结论和反馈的位置 |

完整的派工顺序与 CLI 参数见 [协调者说明](AGENTS.md)。验收失败时，父会话把本轮反馈交还原 work 会话；修复后的新候选重新测量，并交还原 test 会话复审。

`test` 可参考同一份[验收设计方法与可运行反例](../testing/README.md)。
