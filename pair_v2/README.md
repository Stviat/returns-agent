# 第二轮商品定位

本轮以 `distill_v1/results/sft` 为训练起点。每个账户有六条商品明细。两份订单表只改动一格，让同一句退货请求分别出现一条和两条匹配。目标明细和改动行在列表中的位置随机。第三个回合沿用双匹配订单，模拟用户给出签收日期。训练与验收使用不同的话术和编号，亦避开项目既有训练、指导及困难集的明细号与订单号。

## 复现

从项目根目录执行。数据构造与报告只需 Python；GPU 训练使用第一轮的 PyTorch、Transformers、Accelerate 和 PEFT 环境。训练数据混入 240 条第一轮训练题，评测用的既有困难集及原保留集只用于回归检查。

```bash
python -B pair_v2/data.py
python -B pair_v2/run.py /path/to/models /path/to/first-run/sft /path/to/new-results
```

`run.py` 要求输出目录为新路径。依次运行第一版评测、240 步成对训练、第二版适配器重载和同条件评测。模型只看到订单、用户消息以及已有对话。训练针对动作 JSON 算交叉熵，为区分 select 和 clarify 的首个不同 token 增加权重。正式训练使用的第一版适配器权重 SHA-256 为 `ff87bf8a582c3c103b4b6e405b17843f2e62dd05e018c9beef43d37332512d49`。

本次结果置于 `pair_v2/results`。运行 `python -B pair_v2/report.py` 可复核预测、使用临时 SQLite 数据库回放两轮流程并生成中文报告。网页的模型接入方式与这一离线训练实验独立。
