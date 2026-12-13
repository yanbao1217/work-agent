# 请求字段

所有请求都有 `operation` 和 `repository`（GitHub.com 的 `owner/repo`）。使用 UTF-8 JSON 文件，标题和正文是字面字符串，换行用 JSON 换行转义。工具直接构造 argv。仅使用已有标签的准确名称。按 UTF-8 字节数选择正文传输方式。1024 字节以内的正文连同原始换行作为 `--body` 的单个参数。超过 1024 字节时，精确命令使用 `--body-file -`，正文通过标准输入传递。先排除凭据，再用结构化文件写入工具保存请求。避免把用户文字插入 shell 命令。

| operation | 对象与参数 |
| --- | --- |
| `create-issue` | `title` 必填。可传 `body`、字符串数组 `labels` 和 `assignees`（支持 `@me`） |
| `comment` | `kind` 为 `pr` 或 `issue`，正整数 `number`，非空 `body` |
| `edit-pr-meta` | PR 的 `number`，至少一个 `title`、`body` 或 `base`。传空字符串正文可清空描述 |
| `pr-state` | `number`，`action` 为 `close`、`reopen` 或 `ready` |
| `issue-state` | `number`，`action` 为 `close` 或 `reopen`。关闭时 `reason` 可选 `completed` 或 `not planned` |
| `label` | `kind`、`number`，`action` 为 `add` 或 `remove`，`label` 为一个已有标签 |

编辑标题的请求示例

```json
{"operation":"edit-pr-meta","repository":"acme/widget","number":12,"title":"Clarify retry policy"}
```

## 确认与恢复

`preview.json` 保存完整命令、发布内容、前值、期望结果和回退说明。长正文的标准输入取自 request.body。digest 绑定整份预览。相同请求再次 prepare 只能取回仍待确认的预览。

每个 RUN 串行执行。状态变化时先写 `write-proof.json`，记录预览与状态的摘要，再写 `state.json`。两份执行记录落盘后才允许发出写请求。用原 RUN 执行 status 核对，事件见 `repo-write_*.log`。

| 结果 | 处理 |
| --- | --- |
| `prepared` 或 `stale` | 前者等待本次确认。后者说明目标已变化，另开 RUN 重新预览。 |
| `executing` 或 `unverified` | 有回执或可核对字段时只读复查。创建或评论丢失回执时按 `manual_check_url` 人工核查。相同标题或正文不能证明成功。禁止重发。 |
| `verified` | 展示已核实的结果。重复查询使用本地证据，反映核实时的状态。若要了解当前远端内容，另做只读查询。 |
| 本地证据缺失或冲突 | 保留原目录，按报错人工核查 GitHub。旧版 RUN 缺少独立记录、写两份文件之间中断或单独恢复旧状态均按此处理。禁止补造记录或重试写入。核实尚未执行且仍需操作时，另开 RUN 重新预览和确认。 |

这项保护依赖同一 RUN 的独立记录。整目录回滚、跨目录重复提交或同时改写所有证据超出本地核验范围。远端查询和写入之间仍可能发生并发变更。
