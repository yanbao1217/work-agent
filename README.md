# work-agent（PR 解读）

输入一个 PR 链接，快速知道"这个 PR 改了哪些地方、每处修改对应什么功能"。

## 安装

```bash
git clone https://github.com/{你的用户名}/work-agent.git
cd work-agent
```

## 使用方式

在本项目根目录启动 Claude Code：

```bash
claude
```

然后在会话中：

```
/pr-explain https://gitcode.com/cann/ops-nn/pull/10061 这个 PR 改了什么
/pr-explain https://github.com/{owner}/{repo}/pull/123 帮我解读这个 PR
```

也支持自然语言触发（给出 PR 链接 + 问"改了什么/对应什么功能"即可）。

## 输出

1. **会话内展示**：一句话概述 + "修改点 → 功能"对照表 + 按功能分组解读 + 影响面
2. **落盘文档**（确认后）：`docs/pr-explain-{platform}-{repo}-{n}.md`
3. **过程日志**：`logs/pr-explain_{YYYYMMDD}_{HHMMSS}.log`

## 前置条件

| 项 | 说明 |
|----|------|
| `GITCODE_TOKEN` | 环境变量，GitCode 个人访问令牌（必需） |
| `GITHUB_TOKEN` / `gh` CLI | 可选。GitHub 公开仓库可匿名读取（限速 60 次/小时，单次解读足够）；私有仓库需要 |
| git / curl / python3 | 必需 |

代理环境（http_proxy）已适配：GitCode 克隆自动直连，GitHub 自动走代理。

## 支持

- **平台**：GitCode（`/pull/`、`/pulls/`、`/merge_requests/`）+ GitHub（`/pull/{n}`）
- **大 PR**：≤30 文件全量分析；31~100 核心深读+测试聚合；>100 目录级分层并注明深读范围

## 限制

本工具只读：不评论、不更新 PR、不创建 Issue、不做任何远程写操作。
