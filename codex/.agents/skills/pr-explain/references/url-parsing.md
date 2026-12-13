# URL 格式识别与解析

识别和解析双平台（GitCode / GitHub）的 PR URL。

---

## 平台识别

按 host 判断平台：

| host | 平台 |
|------|------|
| `gitcode.com` | GitCode |
| `github.com` | GitHub |

其他 host → 列出支持的两平台格式，请用户提供正确链接。

---

## PR URL 格式

### GitCode（三种形式）

| 格式 | 示例 |
|------|------|
| `/pull/{n}` | `https://gitcode.com/{owner}/{repo}/pull/123` |
| `/pulls/{n}` | `https://gitcode.com/{owner}/{repo}/pulls/123` |
| `/merge_requests/{n}` | `https://gitcode.com/{owner}/{repo}/merge_requests/123` |

### GitHub（单数 pull，容忍网页 tab 尾缀）

| 格式 | 示例 |
|------|------|
| `/pull/{n}` | `https://github.com/{owner}/{repo}/pull/123` |
| `/pull/{n}/files` | `https://github.com/{owner}/{repo}/pull/123/files`（解析时截断尾缀） |
| `/pull/{n}/commits`、`/pull/{n}/diff` | 同上，截断尾缀后按 `/pull/{n}` 处理 |

---

## 解析规则

从 URL 中提取统一四元组：

| 提取项 | 说明 |
|--------|------|
| `platform` | `gitcode` / `github` |
| `owner` | 组织或用户名 |
| `repo` | 仓库名 |
| `pr_number` | PR 编号 |

### 示例

```
输入: https://gitcode.com/cann/ops-nn/pulls/10061
输出: platform=gitcode, owner=cann, repo=ops-nn, pr_number=10061

输入: https://github.com/torvalds/linux/pull/1/files
输出: platform=github, owner=torvalds, repo=linux, pr_number=1
```

---

## 关联 Issue 链接解析（Step 2 使用）

PR body 中出现的 Issue 引用也要解析：

| 模式 | 示例 | 处理 |
|------|------|------|
| 文本引用 | `关联Issue #5679` / `Fixes #123` | 提取编号，默认同仓库 |
| 完整 URL | `https://gitcode.com/{owner}/{repo}/issues/456` | 按同平台 URL 解析（GitHub body 里的 issue 链接可能**跨仓库**，必须按 URL 解析，不能默认同仓） |

---

## 错误处理

| 错误场景 | 处理方式 |
|----------|----------|
| host 不是 gitcode/github | 提示本项目仅支持这两个平台，请提供正确链接 |
| URL 格式不匹配 | 提示用户检查链接格式（列出支持的形式） |
| 链接无法访问 | 检查是否为私有仓库，提示用户确认权限或提供 token |
