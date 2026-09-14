# 克隆与 PR 代码获取指南（双平台）

获取 PR 完整代码上下文的唯一可靠方式是克隆仓库。仅靠 API diff 缺少上下文，无法做功能解读。

---

## 完整流程

```
1. 克隆上游仓库（--depth=500）
   └── git clone --depth=500 https://{host}/{owner}/{repo}.git /tmp/pr_explain_{owner}_{repo}_{timestamp}

2. 获取 PR 分支（按平台取 ref）
   └── GitCode:  git fetch origin +refs/merge-requests/{n}/head:pr_{n}
   └── GitHub:   git fetch origin +refs/pull/{n}/head:pr_{n}

3. 检出 PR 分支
   └── git checkout pr_{n}

4. 获取 base 分支并计算 merge-base
   └── git fetch origin {base_ref}:base_branch
   └── MERGE_BASE=$(git merge-base base_branch pr_{n})

5. 变更统计（变更清单以此为准，不用 API）
   └── git diff --numstat $MERGE_BASE pr_{n}      # 每文件 +行/-行
   └── git diff --name-status $MERGE_BASE pr_{n}  # 每文件状态 A/M/D/R
   └── git diff --shortstat $MERGE_BASE pr_{n}    # 汇总 +X -Y N files

6. 读取文件（功能解读用，PR 版与 base 版对照）
   └── git show pr_{n}:{file_path}
   └── git show base_branch:{file_path}
   └── 或直接 Read 工作目录文件（已 checkout pr_{n}）
```

**base_ref 来源**：优先用 Step 2 API 返回的 `base.ref`；API 不可用时 `git remote show origin` 的 HEAD 分支兜底。

---

## 代理策略矩阵（核心差异）

两个平台对代理的偏好**相反**：

| 操作 | GitCode | GitHub |
|------|---------|--------|
| git clone / fetch | **先禁代理直连**，失败回退带代理重试一次 | **先走 env 代理**，失败回退禁代理直连重试一次 |
| curl API | 默认走 env 代理（两平台经代理均验证可通） | 同左 |

### GitCode 克隆（禁代理直连）

```bash
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY
git -c http.proxy= -c https.proxy= clone --depth=500 https://gitcode.com/{owner}/{repo}.git /tmp/pr_explain_{owner}_{repo}_{ts}
# fetch 同样带 -c http.proxy= -c https.proxy=
```

依据：GitCode 在国内通常无需代理，且代理常导致 clone 卡死或 401（既有固化实践）。

### GitHub 克隆（优先走代理）

```bash
# 直接用环境代理（curl/git 默认行为），失败时再：
git -c http.proxy= -c https.proxy= clone --depth=500 https://github.com/{owner}/{repo}.git ...
```

---

## PR ref 对照表

| 平台 | fetch 命令 | 说明 |
|------|-----------|------|
| GitCode | `git fetch origin +refs/merge-requests/{n}/head:pr_{n}` | 无需访问 fork 仓库 |
| GitHub | `git fetch origin +refs/pull/{n}/head:pr_{n}` | GitHub 原生 pull ref，含 fork PR；公开仓无需认证 |

---

## 错误处理

| 错误 | 原因 | 解决 |
|------|------|------|
| clone 超时/卡死 | 平台与代理不匹配 | 按矩阵切换代理策略重试一次 |
| fetch ref 报错 `couldn't find remote ref` | PR 编号错误或已删除 | 核对编号；GitHub 已删除分支的旧 PR 也可能无此 ref |
| merge-base 失败 | --depth=500 不够深（大 PR） | `git fetch --deepen=500` 后重试 |
| 私有仓 403 / 要求认证 | 无权限 | GitCode 检查 GITCODE_TOKEN（git 场景配 credential）；GitHub 需 token 或 ssh |

---

## 反模式

- ❌ 用 API（`contents/`、`git/blobs/`、`raw.` 域名）逐文件取内容——缺上下文、行号可能与 PR 分支不一致、大量请求浪费限速额度
- ❌ GitCode 克隆不处理代理直接跑（环境有代理时会卡死）
- ❌ 从 diff 输出推算行号——读文件用 Read 工具或 `git show`，行号才可靠
