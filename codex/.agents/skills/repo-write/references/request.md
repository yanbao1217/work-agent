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

`preview.json` 保存完整命令、发布内容、前值、期望结果和回退说明。长正文的标准输入取自 request.body。相同请求再次 prepare 可取回已准备的预览。确认后的 SHA-256 与整份预览绑定。`state.json` 在写操作发出前持久化执行状态，锁用于串行化同一运行的命令。失去创建或评论的唯一回执时，即使存在相同标题或正文，也须人工核查该对象。`manual_check_url` 仅供核查，不能当作成功回执。无唯一回执时，重复 status 不会再请求无法定位本次操作的列表。已知回执或可核对变更字段时仍执行只读查询。GitHub 查询与写命令之间存在短暂时间窗口，外部并发修改可能造成读回不符。

`status` 报告 `prepared`（等待确认）、`stale`（需重新准备）、`executing` / `unverified`（只读复核）或 `verified`（附结果）。本地 JSONL 事件见同目录的 `repo-write_*.log`。
