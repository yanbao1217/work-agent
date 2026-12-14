# 任务契约与门禁

本目录对可信仓库运行。已有独立候选和任务可跳过首步。

```sh
PYTHONPATH=.. python3 -B -m work_agent workspace --repo "$SOURCE"
# work 为 REPO，task 为 TASK，草稿放 scratch
PYTHONPATH=.. python3 -B -m work_agent check --repo "$REPO" --task "$TASK"
# out 为 OUT，review 时 test 写 OUT/review.json
PYTHONPATH=.. python3 -B -m work_agent verify --out "$OUT"
```

`TASK/contract.json` 写 goal、base、带唯一 ID 的 acceptance 与 constraints。work 自主实现、自测并在副本提交。test 独立写 `TASK/acceptance/test_acceptance.py` 并核查原件。可并行，按需传递上下文。

过程文件放 `/tmp/work-agent/`。复测自动另存。仅现场 verify 返回 passed 可交付对应提交，附 OUT 和 decision_sha256。交付物移出并[复核封存](README.md#迁移与归档)后再清理本次目录。勿擅自提交原仓库，合并由人决定。
