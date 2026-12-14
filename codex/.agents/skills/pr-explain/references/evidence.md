# 按需取证

使用 Python 3.9+、Git。GitHub 支持 `/pull/N`，优先使用环境中的 `GH_TOKEN` 或 `GITHUB_TOKEN`，也可用已登录的 `gh`，公开仓库可匿名访问。GitCode 支持 `/pull/N`、`/pulls/N`、`/merge_requests/N`，API 需要本地 `GITCODE_TOKEN`。Git 拉取使用本机 HTTPS 凭据。不要索取、打印或把凭据写入 URL。

## 翻页与续读

- `collect --files N` 同时给出前 N 个文件，N 为 1 至 200。只查概况时省略该参数。若有 next_offset，用 `python3 -B tools/pr_explain.py inspect --run "$RUN" --offset "$NEXT_OFFSET"` 继续。后续用 offset 加本页条数与 total 比较，直到读完所需范围。
- 多文件示例为 `python3 -B tools/pr_explain.py inspect --run "$RUN" --path="$CODE" --path="$TEST"`。路径须互异且属于该 PR。按输入顺序检查 patches 各项。正文和文本补丁用 `--offset`（从 0 起）和 `--limit`（1 至 200，默认 30）选择行，total 是总行数。
- 同一行范围先统一换行并脱敏，每次至多返回 12,000 个字符。clipped 为真时保持原行范围和路径，按 next_char_offset 逐段续读。批次中只续读目标文件，正文改用 `--section body`。示例假定首段使用默认行范围。

```sh
python3 -B tools/pr_explain.py inspect --run "$RUN" --path="$CODE" --char-offset "$NEXT_CHAR_OFFSET"
```

只拼接正文或 diff 字段，段间不加换行。最后一段没有 next_char_offset。长文本各段的 text_sha256 须相同，并等于拼接结果按 UTF-8 计算的 SHA-256。若重新采集、版本或校验值变化，丢弃旧片段，重新核对。读完一个行范围后仍需根据 total 判断是否还有后续行。

## 补足证据

- `summary.json` 保存元数据、文件、提交标题、Git 目录与三个 SHA。只选问题涉及的字段。文件统计来自 Git，二进制增删行为 null，重命名另含 `old_path`。Git 提交范围为 `base..head`。
- 需要关联事项时，从 `issues` 选一项运行 `python3 -B tools/pr_explain.py issue --run "$RUN" --ref 'owner/repo#12'`，检查返回文件的标题和相关段落。先核对类型和内容。若引用指向另一个 PR、无法读取或与行为无关，写明缺口，不能仅凭关闭关键词认定问题已解决。
- 查看指定版本某个符号的调用者可用 `git -C "$GIT_DIR" grep -n -F -e "$SYMBOL" "$HEAD_SHA" -- "$DIR"`。旧文件使用 `git -C "$GIT_DIR" show "$MERGE_BASE_SHA:$OLD_PATH"`，新文件使用 head 和新路径。变量取自摘要，按字面参数传递，避免读取无关内容。不要执行受审仓库中的脚本。
- 31 至 100 个文件可按模块归并辅助改动，超过 100 个可先按目录定位。注明深读与仅盘点的数量，关键配置、权限变化和兼容性无论规模都要核实。

## 续接和复现

`python3 -B tools/pr_explain.py status --run "$RUN"` 离线核对上次摘要和 Git 对象。查看最新状态时重跑同一 collect，重新读取 API 并复用匹配版本。元数据与 Git 不一致时重取，HTTP 错误先检查权限、地址和限流，缺少共同祖先时检查历史是否完整。需要保留旧版或切换 PR 时使用新目录。报告路径区分平台、仓库所有者、仓库、编号和版本。

离线复现可在 collect 后同时传 `--source "$REPO" --metadata "$FILE"`。使用完整本地 Git 仓库和 REST 格式 JSON，含 `number`、`title`、`body`、`base` 与 `head`（各含本地分支 `ref` 及 40 位 `sha`）。推荐带上 `html_url` 以核验仓库身份。注明证据来自本地回放。
