# 多订单工作台和训练前开发集

在项目根目录运行以下命令，打开 8000 端口即可查看三笔订单、六件明细。工作台共用原先的 SQLite 退货规则。第一次打开会新建草稿，刷新页面会找回它。要重新申请同一明细，可以先在原任务撤销已提交的申请。经典两件耳机演示仍可从导航打开。

```bash
python -m pip install -r requirements.txt
python -m uvicorn returns_api:create_app --factory --host 0.0.0.0 --port 8000
```

人工操作和离线报告在普通 Codespace 即可使用。输入自由文本获取新建议时，服务端读取 `RETURNS_MODEL` 和 `RETURNS_OLLAMA_URL`。建议只读，选择、资格检查、用户确认、提交和撤销走原办理接口。

## 数据和结果

- [题本](题本.md) 含 100 段独立用户原话，各自附完整订单表、业务日、当前草稿和参考动作。
- [对照报告](对照报告.md) 给出逐题实际预测。原始输出、输入 token 摘要、版本和解码设置在 `results/`。
- `questions.tsv` 是手写意图、场景变体和参考决策。`scenes.py` 展开日期、品名、编号和明细顺序，检查可退性标签，生成 `dev100.jsonl`。每题共用三单六明细的基础结构，记录值按题变化。
- 两个模型在固定状态各决策一次。草稿表达上文的选择。模拟题不会向办理接口发起确认或提交。参考答案仅供评测，原始模型接收订单、用户话语和动作说明。

在项目根目录用 `python hard100/report.py` 可从随包原始输出复核评分。复跑 GPU 推理时，为每个模型准备对应快照目录及 `revision.txt`，使用带 CUDA、PyTorch、Transformers 和 Accelerate 的环境。命令中的 `/path/to/models` 指向两个模型目录的上一级。每次运行使用新的结果目录。

```bash
python hard100/evaluate.py Qwen3-1.7B /path/to/models results-new
python hard100/evaluate.py Qwen3-4B /path/to/models results-new
```
