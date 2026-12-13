# 按需取证

使用 Python 3.9+、Git。GitHub 支持 `/pull/N`，优先使用环境中的 `GH_TOKEN` 或 `GITHUB_TOKEN`，也可用已登录的 `gh`，公开仓库可匿名访问。GitCode 支持 `/pull/N`、`/pulls/N`、`/merge_requests/N`，API 需要本地 `GITCODE_TOKEN`。Git 拉取使用本机 HTTPS 凭据。不要索取、打印或把凭据写入 URL。

## 补足证据

- 多文件示例为 `python3 tools/pr_explain.py inspect --run "$RUN" --path="$CODE" --path="$TEST"`，返回有序 `patches`。路径须互异且属于该 PR。每个文件独立按 `--offset`（从 0 起）与 `--limit`（1 至 200）分页。检查每项的 total 与 clipped。片段截断时缩小范围，超长单行改用固定版本的 git show 定位。

- `summary.json` 保存元数据、文件、提交标题、Git 目录与三个 SHA。只选问题涉及的字段。文件统计来自 Git，二进制增删行为 null，重命名另含 `old_path`。Git 提交范围为 `base..head`。
- 需要关联事项时，从 `issues` 选一项运行 `python3 tools/pr_explain.py issue --run "$RUN" --ref 'owner/repo#12'`，检查返回文件的标题和相关段落。先核对类型和内容。若引用指向另一个 PR、无法读取或与行为无关，写明缺口，不能仅凭关闭关键词认定问题已解决。
- 查看指定版本某个符号的调用者可用 `git -C "$GIT_DIR" grep -n -F -e "$SYMBOL" "$HEAD_SHA" -- "$DIR"`。旧文件使用 `git -C "$GIT_DIR" show "$MERGE_BASE_SHA:$OLD_PATH"`，新文件使用 head 和新路径。变量取自摘要，按字面参数传递，避免读取无关内容。不要执行受审仓库中的脚本。
- 31 至 100 个文件可按模块归并辅助改动，超过 100 个可先按目录定位。注明深读与仅盘点的数量，关键配置、权限变化和兼容性无论规模都要核实。

## 续接和复现

`python3 tools/pr_explain.py status --run "$RUN"` 离线核对上次摘要和 Git 对象。查看最新状态时重跑同一 collect，重新读取 API 并复用匹配版本。元数据与 Git 不一致时重取，HTTP 错误先检查权限、地址和限流，缺少共同祖先时检查历史是否完整。需要保留旧版或切换 PR 时使用新目录。报告路径区分平台、仓库所有者、仓库、编号和版本。

离线复现可在 collect 后同时传 `--source "$REPO" --metadata "$FILE"`。使用完整本地 Git 仓库和 REST 格式 JSON，含 `number`、`title`、`body`、`base` 与 `head`（各含本地分支 `ref` 及 40 位 `sha`）。推荐带上 `html_url` 以核验仓库身份。注明证据来自本地回放。
