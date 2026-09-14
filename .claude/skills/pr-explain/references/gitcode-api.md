# GitCode API 参考文档（只读部分）

基础地址：`https://api.gitcode.com/api/v5`

> 本文档只收录 pr-explain 需要的 **4 个 GET 端点**（读 PR 详情 / PR commits / Issue 详情 / 评论列表）。本 skill 为只读工具，没有任何写操作。

---

## 1. 获取 PR 详情

```bash
curl -sS --max-time 30 "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/pulls/{number}?access_token=${GITCODE_TOKEN}"
```

**返回字段**：

| 字段 | 类型 | 说明 |
|------|------|------|
| `number` | int | PR 编号 |
| `title` | string | PR 标题 |
| `body` | string | PR 描述（意图信号的核心来源） |
| `state` | string | 状态（`open` / `closed`） |
| `user.login` | string | 作者用户名 |
| `head.ref` / `head.sha` | string | 源分支名 / 最新 commit（fork 场景见 `head.repo.full_name`） |
| `base.ref` | string | 目标分支名（克隆后 fetch base 分支用） |
| `merged` / `mergeable` | bool | 是否已合并 / 可合并 |

> **实测修正（2026-09，PR cann/ops-nn#10061）**：`commits` / `additions` / `deletions` / `changed_files` 字段可能返回 **null**，不能依赖。变更统计一律以克隆后 `git diff --numstat` 为准（见 [clone-guide.md](clone-guide.md)），commit 数以 `/pulls/{n}/commits` 实际返回条数为准。

**JSON 解析**（本机无 jq，统一用 python3）：

```bash
curl -sS "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/pulls/{number}?access_token=${GITCODE_TOKEN}" \
| python3 -c "
import json,sys
d=json.load(sys.stdin)
print('title:', d.get('title'))
print('state:', d.get('state'), '| mergeable:', d.get('mergeable'))
print('head:', d.get('head',{}).get('ref'), d.get('head',{}).get('sha'))
print('base:', d.get('base',{}).get('ref'))
print('author:', d.get('user',{}).get('login'))
print('body:', (d.get('body') or '')[:800])
"
```

## 2. 获取 PR Commits

commit 标题列表是功能解读的意图信号（一个 PR 常由多个功能性 commit 组成）：

```bash
curl -sS --max-time 30 "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/pulls/{number}/commits?access_token=${GITCODE_TOKEN}" \
| python3 -c "
import json,sys
for c in json.load(sys.stdin):
    print(c.get('sha','')[:8], c.get('commit',{}).get('message','').splitlines()[0] if c.get('commit',{}).get('message') else '')
"
```

## 3. 获取关联 Issue 详情

PR body 中解析出 Issue 编号后（见 [url-parsing.md](url-parsing.md)），读取 Issue 正文补充意图背景：

```bash
curl -sS --max-time 30 "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/issues/{issue_number}?access_token=${GITCODE_TOKEN}"
```

**响应字段**：`title`（标题）、`body`（正文）、`state`（open/closed）、`labels`（标签）。

## 4. 获取已有评论列表（可选）

了解 PR 上的讨论背景（可选，一般用于理解争议点）：

```bash
curl -sS --max-time 30 "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/pulls/{number}/comments?access_token=${GITCODE_TOKEN}"
```

---

## 错误处理

### HTTP 状态码

| 状态码 | 说明 | 处理方式 |
|--------|------|----------|
| 200 | 成功 | 正常处理响应 |
| 401 | Token 无效或过期 | 重新走 env-check 的"询问用户提供新 token"分支 |
| 403 | 无权限访问 | 多半是私有仓库，询问用户 token；若确认 token 有效则检查权限范围 |
| 404 | 资源不存在 | 确认 owner/repo/编号是否正确 |
| 429 | 请求频率限制 | 等待后重试 |

### 错误响应格式

```json
{
  "error_code": 404,
  "error_code_name": "NOT_FOUND",
  "error_message": "错误描述",
  "trace_id": "abc123def456"
}
```

---

## 与 GitHub API 的鉴权差异（防混淆）

| 平台 | 鉴权方式 |
|------|----------|
| GitCode | URL 查询参数 `?access_token={token}` |
| GitHub | 请求头 `-H "Authorization: Bearer {token}"` |

两者**不能混用**。GitHub 侧详见 [github-api.md](github-api.md)。

---

## 命令速查

```bash
# PR 详情
curl "https://api.gitcode.com/api/v5/repos/$OWNER/$REPO/pulls/$PR?access_token=$GITCODE_TOKEN"

# PR commits
curl "https://api.gitcode.com/api/v5/repos/$OWNER/$REPO/pulls/$PR/commits?access_token=$GITCODE_TOKEN"

# Issue 详情
curl "https://api.gitcode.com/api/v5/repos/$OWNER/$REPO/issues/$ISSUE?access_token=$GITCODE_TOKEN"

# PR 评论列表（可选）
curl "https://api.gitcode.com/api/v5/repos/$OWNER/$REPO/pulls/$PR/comments?access_token=$GITCODE_TOKEN"
```
