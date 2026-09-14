# GitHub 写操作 API 参考

本文件是 repo-write skill 的命令手册：降级链、命令矩阵、读回验证、错误处理、禁用清单。

---

## 降级链（写操作专用，与读类不同）

| 级 | 方式 | 适用 | 降级条件 |
|----|------|------|----------|
| 1 | gh CLI 子命令 | 全部白名单操作（主路径） | gh 不存在或未登录（Step 0 已阻塞，运行中极少触发） |
| 2 | `gh api` 调 REST/GraphQL | gh 子命令盲区：删评论、ready→draft 反向等 | gh 子命令无对应功能或返回不支持的错误 |
| 3 | curl + `GITHUB_TOKEN` 环境变量 | gh 整体不可用 | 最后兜底；token 走 header，**绝不出现在命令行参数与日志中** |

**关键规则**：
- 读类命令（`view` / `label list`）失败可换级重试
- **写类命令失败后换级重发，必须回到 Step 4 重新预览确认**——防止"第一级其实已成功、换级重发造成重复创建"

---

## 命令矩阵

### 核心组 A：Issue

| 操作 | gh 命令 | 关键参数 | REST 端点 |
|------|---------|----------|-----------|
| 创建 Issue | `gh issue create -R {o}/{r} --title "{t}" --body-file {f} --label "{l}" --assignee "@me"` | `--label` 可重复传；`@me` 指当前登录账号；stdout 返回 issue URL | `POST /repos/{o}/{r}/issues` |
| 评论 Issue | `gh issue comment {n} -R {o}/{r} --body-file {f}` | stdout 返回评论 URL（含 comment id） | `POST /repos/{o}/{r}/issues/{n}/comments` |
| 编辑 Issue | `gh issue edit {n} -R {o}/{r} --title "{t}" --body-file {f} --add-label "{l}" --remove-label "{l}"` | 只传被修改字段 | `PATCH /repos/{o}/{r}/issues/{n}` |
| 关闭 Issue | `gh issue close {n} -R {o}/{r} --reason "{completed\|not planned}"` | `--reason` 缺省为 completed | `PATCH`（state 字段） |
| 重开 Issue | `gh issue reopen {n} -R {o}/{r}` | | 同上 |

### 核心组 B：PR 评论与元信息

| 操作 | gh 命令 | 关键参数 | REST 端点 |
|------|---------|----------|-----------|
| 评论 PR | `gh pr comment {n} -R {o}/{r} --body-file {f}` | PR 与 Issue 共用评论端点 | `POST /repos/{o}/{r}/issues/{n}/comments` |
| 编辑 PR 元信息 | `gh pr edit {n} -R {o}/{r} --title "{t}" --body-file {f} --base "{branch}"` | **只传被修改的字段**；`--base` 改动必须在预览中作"旧值→新值"对照 | `PATCH /repos/{o}/{r}/pulls/{n}`（**base 只能走 pulls 端点**） |

### 核心组 C：PR 状态与标签

| 操作 | gh 命令 | 约束 | REST |
|------|---------|------|------|
| 关闭 PR | `gh pr close {n} -R {o}/{r}` | **禁用 `--delete-branch`**（删远程分支超出元信息边界） | `PATCH /pulls/{n}`（state） |
| 重开 PR | `gh pr reopen {n} -R {o}/{r}` | | 同上 |
| draft 转正 | `gh pr ready {n} -R {o}/{r}` | 仅 draft→ready 单向；反向不支持（见禁用清单） | GraphQL `markPullRequestReadyForReview` |
| PR 打/移除标签 | `gh pr edit {n} -R {o}/{r} --add-label "{l}"` / `--remove-label "{l}"` | label 必须已存在（存在性预检见下） | `POST` / `DELETE /repos/{o}/{r}/issues/{n}/labels{/name}` |

### 附属组（前置配置与撤销，同样走预览确认）

| 操作 | gh 命令 | 说明 |
|------|---------|------|
| 创建标签 | `gh label create "{l}" -R {o}/{r} --color "{6位hex}" --description "{d}"` | label 不存在且用户选"创建"时，作为**前置命令并入同一预览** |
| 删除评论 | `gh api -X DELETE repos/{o}/{r}/issues/comments/{id}` | 仅评论作者或仓库管理员；comment id 从评论 URL 提取（`#issuecomment-{id}`） |
| 标签存在性预检 | `gh label list -R {o}/{r} --limit 100` | 读类，Step 3 用 |

### 读回验证组（Step 6 用，全部只读）

```bash
gh issue view {n} -R {o}/{r} --json number,title,state,labels,url
gh pr view {n} -R {o}/{r} --json number,title,state,baseRefName,isDraft,labels,url
```

---

## 错误处理表

| 状态码/场景 | 含义 | gh 典型输出 | 处理 |
|------|------|-------------|------|
| 404（label） | 标签不存在（create 整单失败，**无半成品副作用**） | `could not add label: 'x' not found` / `Could not add label(s)` | AskUserQuestion 三选：创建同名标签（`gh label create` 并入预览）/ 换已有标签 / 跳过标签；修正后回 Step 4 |
| 403 | 无写权限（非协作者）或 token 权限不足 | `Resource not accessible ...` | **停止，不重试**；说明当前账号对目标仓库的权限现状；提示需协作者权限或换 token |
| 404（对象） | 编号不存在，**或**私有仓无权限（GitHub 用 404 掩盖权限） | `GraphQL: ... not found` / `Not Found` | 先只读 `gh pr/issue view` 核实；按"核对编号"与"确认访问权限"两种归因分别提示 |
| 422 | 指派非协作者 / base 分支不存在 / 对 closed 或 merged PR 改 base | `Validation Failed` | 按失败字段定位，修正载荷后回 Step 4 |
| 401 | token 失效 | `Bad credentials` | 回 Step 0 复查 `gh auth status`，询问处理 |
| 超时/网络中断 | create 类尤其危险（不确定是否已建） | 无响应 | **绝不自动重发**；先只读核查目标是否已创建，再决定下一步 |

注：PR 的 title/body 用 `PATCH /issues/{n}` 也可改（PR 复用 issue 编号空间），但 **base 只能 `PATCH /pulls/{n}`**——gh 已封装此差异；走 REST 降级（级 2/3）时必须注意。

---

## 禁用命令/flag 清单（本 skill 一律不得出现）

| 禁用项 | 原因 |
|--------|------|
| `gh pr merge` 及一切合并命令 | 超出元信息边界，不可逆 |
| `gh pr close --delete-branch` | 删除远程分支 = 对仓库 refs 的破坏性写 |
| ready→draft 反向（GraphQL convertPullRequestToDraft） | gh 无官方命令；本 skill 不承诺 |
| `--edit-last`（评论类便捷 flag） | 隐式修改既有内容，绕过预览 |
| `--force` / `--recover` 等恢复/强改类 flag | 语义不明且绕过确认 |
| 一切 `git push` / `git commit --amend` 远端操作 | 本 skill 不推代码 |
| curl 命令行中出现明文 token | token 只能来自环境变量且不打印 |

---

## 命令速查

```bash
# 创建（stdout 返回 URL）
gh issue create -R {o}/{r} --title "{t}" --body-file {f} --label "{l}" --assignee "@me"

# 评论（PR/Issue 同端点）
gh issue comment {n} -R {o}/{r} --body-file {f}
gh pr comment {n} -R {o}/{r} --body-file {f}

# 编辑元信息（只传被改字段）
gh pr edit {n} -R {o}/{r} --title "{t}" --body-file {f} --base "{b}"
gh issue edit {n} -R {o}/{r} --title "{t}" --body-file {f}

# 状态与标签
gh pr close {n} -R {o}/{r} && gh pr reopen {n} -R {o}/{r} && gh pr ready {n} -R {o}/{r}
gh pr edit {n} -R {o}/{r} --add-label "{l}" --remove-label "{l}"
gh issue close {n} -R {o}/{r} --reason "not planned"

# 读回验证
gh issue view {n} -R {o}/{r} --json number,title,state,labels,url
gh pr view {n} -R {o}/{r} --json number,title,state,baseRefName,isDraft,labels,url

# 附属
gh label list -R {o}/{r} --limit 100
gh label create "{l}" -R {o}/{r} --color "{hex}" --description "{d}"
gh api -X DELETE repos/{o}/{r}/issues/comments/{id}
```
