# 在 L40 复现多订单学生训练

训练入口为 `run.sh`，依次执行 8 条样本的小试、408 条订单决策的 LoRA SFT、教师答案核验、两个对照分支以及四个学生版本的盲测。小试后从原始权重重新开始 SFT。业务网站继续由其已有模型配置提供推理服务。

## 数据

`build.py` 生成 24 个训练账户、16 个教师指导账户和 8 个保留账户。每个账户下有多种订单状态。不同集合的订单号和明细号互不重叠，也避开原困难开发集的编号。保留集使用单独编写的问法。原始困难题、训练、教师指导和保留题的 SHA-256 在 `manifest.json` 中。训练标签由匹配数量、用户意图和模拟退货资格规则确定。

## 训练

使用一张 NVIDIA L40，Python 环境依赖 PyTorch 2.11.0+cu128、Transformers 5.17.0、Accelerate 1.15.0 和 PEFT 0.18.1。复用之前固定的 Qwen3 权重。模型目录中各有一个 `revision.txt`，应与 `experiment.py` 中的快照编号一致。

在订单项目根目录运行。结果目录使用新的空目录，以便保留每次运行的原始记录。

```bash
python -B distill_v1/build.py
bash distill_v1/run.sh /path/to/models /path/to/new-results
```

每条训练输入沿用工作台的系统提示和订单结构。SFT 的交叉熵只计算参考 JSON 动作及其结束符。OPD 每批先由当前学生采样，冻结的 4B 对学生访问的前缀逐 token 给出概率分布，再用教师到学生的 KL 更新学生。精确率校验仅应用于教师对该训练输入的独立贪心回答。每个样本均为一个决策回合。

## 使用结果

自行训练后，指定输出目录中的 `sft`、`control`、`opd` 各有一个 PEFT 适配器，推理时先加载原始 Qwen3-1.7B，再用 `PeftModel.from_pretrained(base, adapter_path)` 加载所选适配器。适配器需配合上述固定版本的基础权重。运行环境自带 tokenizer，输入组装复用 `hard100.scenes.messages`。

`*-loss.jsonl` 保留训练损失、梯度范数和累计动作 token 数。`gate.jsonl` 记录全部教师答案与参考标签，`opd-rollouts.jsonl` 记录学生实际生成。四个版本对两个评测集的逐题原始输出可独立重算。将结果放在 `distill_v1/results` 后运行以下命令。

```bash
python -B distill_v1/report.py
```
