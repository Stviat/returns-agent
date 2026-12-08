# 工作台候选查询与验收

在项目根目录启动 `python -m uvicorn returns_api:create_app --factory --host 0.0.0.0 --port 8000`，进入“多订单退货”。在线助手沿用 `RETURNS_MODEL` 和 `RETURNS_OLLAMA_URL` 配置。L40 离线评测使用第二版 1.7B 适配器。网页输入一句办理请求即可执行只读查询；当助手询问区分字段时，勾选“在刚才的查询条件上补充”可追加信息。选中、确认和提交仍走办理面板。

模型从用户话语中提取等值筛选条件；“同单其他”由服务器从当前选中项确定订单，并排除当前明细。后端使用当前任务所属用户的快照，在全部明细中交叉筛选。多件匹配时挑一个实际有差异的字段追问，唯一匹配时复核退货资格。无法验证的参数会要求用户核对；部分复杂意图转给原有模型决策，定位建议仍需要后端校验。

## 复现

```bash
python -B lookup_eval/build.py
python -B lookup_eval/infer.py /path/to/models pair_v2/results/adapter /path/to/new-results
python -B lookup_eval/report.py
```

最后一步从随包的 `lookup_eval/results` 读取原始模型输出。本机以这些输出替代网络模型调用，对每题创建独立 SQLite 库，核对从真实工作台接口返回的结果、实际候选及任务状态。复测请使用新的输出目录并保留已有记录。

编号解析版本新增 48 道验收题，可运行 `python -B lookup_eval/build_identifiers.py` 重建。推理命令追加 `--splits identifiers` 可单独运行新题。随包的三组原始输出保留了旧后端决策；当前的 `report.py` 使用它们对比新后端，写入[编号验收](编号验收.md)。同一条原话中的 O 编号对应订单，L 编号对应明细；同时出现时需同时匹配。明确只查资格的用户只收到资格结论。
商品名修复的复测可在项目根目录运行 `python -B lookup_eval/report.py --product-names`。这会回放四组共 120 个案例，并将原四题与十个新账户的逐题结果写入[商品名验收](商品名验收.md)。单独重新采集新订单的学生输出时，在上述推理命令末尾加 `--splits product_names`。
用 `python -B lookup_eval/report.py --addresses` 回放包含收货地的全部 128 个案例并生成[收货地逐题验收](收货地验收.md)。新订单真实推理使用 `--splits addresses`。单元测试另行检查学生只提供商品和颜色时的结果。
