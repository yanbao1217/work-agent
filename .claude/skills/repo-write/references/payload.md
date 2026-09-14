# 载荷构造规范

Step 3 载荷构造：把用户口述整理为可预览、可执行的标题/正文/标签/指派。

---

## 字段组织表

| 字段 | 必填 | 默认 | 缺失处理 |
|------|------|------|----------|
| title | 是（创建/改标题类） | — | AskUserQuestion 询问（一次只问一个） |
| body | 评论/创建类：建议有 | 空串 | 评论类缺失必问；编辑类默认**不改**（不传该字段） |
| labels | 否 | 不打标签 | `gh label list` 存在性预检；不存在走三选询问（创建/换已有/跳过） |
| assignees | 否 | 不指派 | 建议 `@me`；指派他人时预期非协作者会 422，按错误表处理 |

---

## 正文组织

### 内联 vs 文件（推荐统一走文件）

| 正文形态 | 传递方式 |
|----------|----------|
| ≤3 行且无 markdown 特殊结构 | `--body "..."`（内联） |
| 其余一切（含代码块/表格/反引号/多段） | 临时文件 + `--body-file` |

> 即使短正文，统一走 `--body-file` 也无坏处且规避转义风险——拿不准就用文件。

### 临时文件规范

- 路径：`tmp/repo-write_{YYYYMMDD}_{HHMMSS}_{op}.md`（`op` 如 `issue_create` / `comment`；tmp/ 已 gitignore）
- 写入用引号定界符 heredoc，**防止 `$`、反引号被 shell 展开**：

```bash
cat > tmp/repo-write_{ts}_comment.md <<'REPO_WRITE_EOF'
正文内容原样写入，$变量 与 `反引号` 均不展开。
REPO_WRITE_EOF
```

- 正文含定界符字样时换一个定界符（如 `REPO_WRITE_EOF_2`）
- 写后 `wc -l` 校验行数是否符合预期
- 文件**保留不删**：日志可追溯"当时发布的原文"

### 正文结构建议（整理稿）

三段式：背景（为什么发）→ 内容（正文主体）→ 来源（"据用户口述整理"）。不虚构事实，详见 safety.md"内容来源规范"。

---

## 标题规范

- 建议 ≤80 字符；带语境前缀（如 `[test]`、`bug:`、`feat:`）时在预览中保留
- 改标题类操作在预览中作"旧值 → 新值"对照

---

## 示例

### 短评论（内联）

```bash
gh pr comment 12 -R yanbao1217/work-agent --body "已验证通过，可以合并。"
```

### 长正文（含代码块，走文件）

````bash
cat > tmp/repo-write_20260914_223001_comment.md <<'REPO_WRITE_EOF'
## 验证结果

全部用例通过：

```bash
CUDA_VISIBLE_DEVICES="" python -m pytest tests/
```

据用户口述整理。
REPO_WRITE_EOF
wc -l tmp/repo-write_20260914_223001_comment.md   # 校验行数

gh issue comment 5 -R yanbao1217/work-agent --body-file tmp/repo-write_20260914_223001_comment.md
````
