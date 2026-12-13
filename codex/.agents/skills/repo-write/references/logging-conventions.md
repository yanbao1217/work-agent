# 日志记录规范（repo-write）

repo-write skill 的日志命名和记录要求。基础规范同Codex 项目目录 AGENTS.md，本文件只列差异与特有要求。

---

## 日志文件命名格式

```
logs/{task_type}_{YYYYMMDD}_{HHMMSS}.log
```

### task_type

| Skill | task_type | 示例文件名 |
|-------|-----------|-----------|
| repo-write | `repo-write` | `logs/repo-write_20260914_220000.log` |

---

## 日志内容要求

七个章节沿用项目规范（基本信息 / 模型交互 / 工具调用 / 错误处理 / 使用的 Skill / API 调用 / 最终结果），写操作场景的强化要求：

### "最终结果"章必须额外记录

- **每个操作的预览全文**（五要素完整存档）
- **用户确认的时间戳**（确认即授权凭证，精确到秒）
- **每个操作的返回 URL**（对象链接 + 评论链接）
- 失败与取消记录：失败归因、用户取消的时间与原因（如有）

### "工具调用"章注意

- 写命令必须完整记录（这是审计线索）
- **因此命令中不得出现 token**：统一走 gh / gh api（token 由 gh 凭证管理，天然不出现在命令行）

---

## 日志自检（任务结束前执行）

```bash
grep -lEi 'gho_[A-Za-z0-9]+|ghp_[A-Za-z0-9]+|Bearer ' logs/repo-write_*.log
```

输出应为空；非空则说明 token 泄漏，立即修日志并排查来源。

---

## 注意事项

- 日志保存在Codex 项目目录 `logs/` 目录下（已 gitignore，不上传）
- 完整日志规范见Codex 项目目录 `AGENTS.md`
- token 一律不写入日志明文，只记录"已获取（来源：gh 登录态）"
