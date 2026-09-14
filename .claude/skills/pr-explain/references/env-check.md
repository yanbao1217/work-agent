# 环境预检（Step 0）

pr-explain 在执行任何业务步骤之前，必须先完成环境预检。预检失败时应立即停止并通过 AskUserQuestion 询问用户，而不是带着不完整的环境继续往下走（否则常见症状：API 401、网络超时、克隆卡死等问题会延迟暴露，浪费排查成本）。

预检遵循一个原则：**能本地解决的不打扰用户，缺了用户才知道的关键输入立刻问**。一次只问一个问题。

---

## 预检项

### 1. Token（按平台必检）

**GitCode PR**：
1. 用户当前消息中是否直接提供了 token（形如 `gitcode_pat_*` 或 32+ 位字母数字串）
2. 环境变量 `GITCODE_TOKEN`：`echo "${GITCODE_TOKEN:+set}"`（只判断存在，不打印明文）
3. 都没有 → AskUserQuestion 询问

**GitHub PR**（与 GitCode 不同，token 缺失**不阻塞**）：
1. `command -v gh` 且 `gh auth status` 返回 0 → 用 gh CLI，无需 token
2. 环境变量 `GITHUB_TOKEN` 或 `GH_TOKEN`（只判存在）
3. 都没有 → **匿名走 REST**（公开仓库可匿名读，限速 60 次/小时，单次解读 3~4 次调用足够）。仅当后续遇到私有仓 403 或限速时，才升级为 AskUserQuestion 询问 token

Token 拿到后只在当前会话临时使用，不写入任何文件、不写入日志明文。

### 2. Git 与基础工具（必检）

```bash
command -v git >/dev/null 2>&1 || echo "MISSING: git"
command -v curl >/dev/null 2>&1 || echo "MISSING: curl"
command -v python3 >/dev/null 2>&1 || echo "MISSING: python3"
```

- 任一缺失 → AskUserQuestion 告知需要安装，询问是否继续
- python3 承担 JSON 解析（本机 jq 未安装，示例统一用 python3，不依赖 jq）
- `command -v gh` 为**可选探测**：缺失不算预检失败，只在预检报告标注"GitHub 将走 REST 链"

### 3. 网络与代理（按需）

本机典型环境设有 `http_proxy/https_proxy=127.0.0.1:7897`。两个平台对代理的偏好**相反**，具体策略矩阵与完整命令见 [clone-guide.md](clone-guide.md)。预检只做一件事：

```bash
env | grep -iE '^(http|https|all)_proxy=' || echo "no proxy in env"
```

检测到代理后按平台分流执行 clone（GitCode 禁代理直连 / GitHub 优先走代理），不要在两处重复实现。

### 4. 临时目录（必检）

```bash
test -w /tmp || echo "MISSING: /tmp not writable"
```

不可写 → AskUserQuestion 询问替代路径。

### 5. 输出目录（必检）

确认 `./docs/` 存在且可写（落盘解读文档的目标位置）。不存在则 `mkdir -p` 创建，无权限则 AskUserQuestion 询问替代路径。

---

## 预检报告格式

预检完成后，向用户输出一段简短的可视化报告（不要 AskUserQuestion，除非有项目失败）：

```
环境预检
  ✅ Token: 已获取（GitCode，来源：env GITCODE_TOKEN）/ GitHub: 匿名（无 token，公开仓可读）
  ✅ Git: git version 2.43.0
  ✅ Curl: 可用
  ✅ Python: python3 3.x（JSON 解析）
  ✅ gh CLI: 未安装（GitHub 走 REST 链）
  ✅ /tmp: 可写
  ✅ docs/: 可写
  ✅ 代理: 已检测到 127.0.0.1:7897（GitCode 克隆将直连，GitHub 将走代理）
预检通过，开始执行 ...
```

任一项失败时，必须先通过 AskUserQuestion 解决该项，不要带着失败项继续。

---

## 何时复用预检

- 同一会话内首次执行时必检
- 后续如果是同一 token、同一会话，可跳过询问，但打印一行"沿用上次会话 token"
- 中途出现 401 / 403，立即重新走"询问用户提供新 token"分支，而不是反复重试

---

## 反模式

- ❌ 跳过预检直接请求 API，让 401 自然暴露
- ❌ 把多个预检失败项打包到一条 AskUserQuestion 里（违反"一次只问一个"）
- ❌ 在日志中打印 token 明文
- ❌ 自动写入 token 到 `~/.bashrc` 或任何持久化文件
- ❌ GitHub 公开仓因无 token 而阻塞询问——匿名可读时直接走
- ❌ 检测到代理后不区分平台，GitCode 克隆带着代理跑（会卡死或 401）
