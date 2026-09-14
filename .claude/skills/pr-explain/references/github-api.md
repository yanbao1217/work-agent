# GitHub API 参考文档

基础地址：`https://api.github.com`

---

## 元信息获取降级链

按优先级依次尝试，每级失败才降级：

| 级 | 方式 | 判定条件 | 降级条件 |
|----|------|----------|----------|
| 1 | gh CLI | `command -v gh` 且 `gh auth status` 退出码 0 | gh 不存在或未登录 |
| 2 | REST 匿名 | 公开仓库（默认先试） | 403 且 `X-RateLimit-Remaining: 0`（限速）或确认私有仓 |
| 3 | REST + token | `GITHUB_TOKEN` / `GH_TOKEN` 存在 | 无 token → AskUserQuestion（现在提供 / 跳过 / 取消） |
| 4 | 纯 git ref | API 整体不可达 | 明示降级："仅代码级解读，无标题/描述等意图信号" |

**公开仓 token 缺失永不阻塞**：匿名限速 60 次/小时，单次解读 3~4 次调用足够。

---

## 1. gh CLI 路径（若存在）

一次拿全元信息，分页/鉴权/限速全免：

```bash
gh pr view {n} -R {owner}/{repo} --json number,title,body,state,baseRefName,headRefOid,commits

# 关联 Issue
gh issue view {issue_number} -R {owner}/{repo} --json title,body,state
```

## 2. REST 路径

### PR 详情

```bash
curl -sS --max-time 30 "https://api.github.com/repos/{owner}/{repo}/pulls/{n}" \
  ${GITHUB_TOKEN:+-H "Authorization: Bearer ${GITHUB_TOKEN}"} \
| python3 -c "
import json,sys
d=json.load(sys.stdin)
print('title:', d.get('title'))
print('state:', d.get('state'), '| merged:', d.get('merged'))
print('head:', d.get('head',{}).get('ref'), d.get('head',{}).get('sha'))
print('base:', d.get('base',{}).get('ref'))
print('author:', d.get('user',{}).get('login'))
print('body:', (d.get('body') or '')[:800])
"
```

**返回字段**：`number/title/body/state/user.login/head.ref/head.sha/base.ref/merged`，以及 `additions/deletions/changed_files`。

> 与 GitCode 不同，GitHub 这三个统计字段**可信**。但为保持双平台一致、减少分支，变更统计仍统一走克隆后 `git diff --numstat`（见 [clone-guide.md](clone-guide.md)）。API 统计可用作交叉校验。

### PR Commits（分页）

```bash
curl -sS "https://api.github.com/repos/{owner}/{repo}/pulls/{n}/commits?per_page=100&page={page}" ...
```

分页循环：`page` 从 1 递增，返回 `length < 100` 时停止。

### 关联 Issue

```bash
curl -sS "https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}"
```

**注意**：GitHub PR body 里的 issue 链接可能**跨仓库**（如 `Fixes other-org/other-repo#123`），必须按 URL / `owner/repo#n` 格式解析出真实的 owner/repo，不能默认与 PR 同仓。

### 明确不使用 `/pulls/{n}/files`

该端点有 3000 文件上限且分页繁琐。变更文件清单统一走 clone 后 `git diff`（与 GitCode 同路，双平台共用一条代码路径）。

---

## 错误处理

| 状态码 | 含义 | 处理方式 |
|--------|------|----------|
| 401 | token 无效 | 换 token 或降级匿名 |
| 403 | 限速 **或** 私有仓无权限 | 看 `X-RateLimit-Remaining` 响应头：为 0 → 限速，等 1 小时或用 token；非 0 → 大概率私有仓/权限问题，走降级链第 3 级询问 token |
| 404 | 不存在 **或** 匿名看私有仓 | 先确认编号；若已知是私有仓，直接走 token 分支 |

**鉴权方式**（与 GitCode 不同）：

```bash
-H "Authorization: Bearer ${GITHUB_TOKEN}"     # GitHub 用请求头
?access_token=${GITCODE_TOKEN}                  # GitCode 用查询参数，勿混用
```

---

## 命令速查

```bash
# gh CLI（若已登录）
gh pr view $PR -R $OWNER/$REPO --json number,title,body,state,baseRefName,headRefOid,commits

# REST PR 详情（匿名或带 token）
curl -sS "https://api.github.com/repos/$OWNER/$REPO/pulls/$PR" ${GITHUB_TOKEN:+-H "Authorization: Bearer ${GITHUB_TOKEN}"}

# REST PR commits（分页）
curl -sS "https://api.github.com/repos/$OWNER/$REPO/pulls/$PR/commits?per_page=100&page=1" 

# 关联 Issue
curl -sS "https://api.github.com/repos/$OWNER/$REPO/issues/$ISSUE" ${GITHUB_TOKEN:+-H "Authorization: Bearer ${GITHUB_TOKEN}"}
```
