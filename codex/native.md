# 任务契约与门禁

在目标仓库外的 TASK 写 `contract.json`。只约定 goal、基线提交 base、可验证的 acceptance 和不可突破的 constraints，后两项用唯一 ID 对应要求。尊重用户给出的范围和方法约束。

work 自主实现和自测。test 独立准备 `TASK/acceptance/test_acceptance.py`，核查结果。可并行，只传各自必要上下文。优先在隔离副本固定候选提交，勿擅自提交原仓库。

从本目录对可信代码运行，REPO 指候选仓库，OUT 是两者之外的新目录。

```sh
PYTHONPATH=.. python3 -B -m work_agent check --repo "$REPO" --task "$TASK" --out "$OUT"
# test 对照实际证据写 OUT/review.json
PYTHONPATH=.. python3 -B -m work_agent verify --out "$OUT"
```

只有 verify 对当前版本返回 passed 才可交付。失败按证据自主处理，复测保留原件并换 OUT。合并由人决定。[格式与恢复](README.md#验收门禁)
