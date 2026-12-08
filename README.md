# 订单售后 Agent

用户说“帮我退星期日签收的收音机”。如果只有一台符合，助手可以直接展示商品，请用户确认；如果两台都在星期日签收，助手要找出能区分它们的线索，比如“送到西厅的，还是送到快递站的？”这个项目用模拟订单实现了从定位商品、核验资格到确认、提交和重试的完整退货流程。

**最快的体验方式**是在仓库根目录运行 `python show_model_trace.py`。只需 Python 标准库，即可看到这笔收音机退货的真实模型输出、工具查到的候选、用户看到的回复，以及最终写入的申请。第二个案例展示一次失败：助手找对了红色保鲜盒，用户要求办理，它却只回答了能否退货。

![多订单退货工作台：导入保温杯订单后改选白色商品，旧商品卡失效，新卡等待确认](docs/orders-tabler.png)

## 在本机或 Codespaces 运行

推荐 Python 3.12。以下命令在仓库根目录执行，适用于 Linux、macOS 和 GitHub Codespaces。Windows PowerShell 的虚拟环境激活命令为 `.\.venv\Scripts\Activate.ps1`。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python run_demo.py
```

`run_demo.py` 用规则驱动对话，通过实际的 FastAPI 接口访问临时 SQLite 库。小林先确认了送到学校的耳机 I1，随后改退送到家的 I2。旧确认提交和 I2 未确认提交都会得到 HTTP 409。I2 重新确认后，脚本模拟“已经写入数据库，但客户端没收到响应”，再重建服务并重试。预期结果是两次拿到同一申请号，**I1 有 0 张申请，I2 有 1 张**。

```bash
python -m uvicorn returns_api:create_app --factory --host 0.0.0.0 --port 8000
```

打开 `/orders`（Codespaces 从端口面板进入）。上面的启动方式默认体验离线规则。要与项目训练过的学生实时对话，用下面的命令启动工作台。

### 使用成对 SFT 学生实时对话

在 GPU 主机上准备评测用的 Python 环境、仓库里的 `final_eval/worker.py`、固定版本的 Qwen3-1.7B 和成对 SFT 适配器。在运行网页的电脑或 Codespace 中配置能访问该主机的 SSH 别名，示例使用 `returns-gpu`。把以下路径换成 GPU 上的实际路径。如训练环境单独安装了 PEFT，可在远程 Python 命令前加 `env PYTHONPATH=/path/to/vendor`。

```bash
python run_student.py --host 0.0.0.0 --port 8005 -- \
  ssh -T -o BatchMode=yes returns-gpu \
  /path/to/venv/bin/python -u /path/to/final_eval/worker.py \
  /path/to/Qwen3-1.7B 70d244cc86ccca08cf5af4e1e306ecf908b1ad5e /path/to/paired-adapter
```

Codespaces 转发 8005 并保持端口私有。本机使用可省去 `--host 0.0.0.0`。启动器对照封存记录核验基础模型版本、适配器和配置文件的 SHA-256，再显示 **Qwen3-1.7B · 成对 SFT**。网页请求通过 SSH 调用 GPU 上的同一个推理脚本，沿用评测的提示词和贪心解码。模型提出查询，候选工具核对订单并生成追问。模型名称显示在工作台顶部，对话中统一由「售后助手」回复。退出启动器会关闭推理进程。权重需单独准备，仓库提供训练和评测代码。

### 用自己的订单试一次

展开「导入自己的订单」，下载 [CSV 示例](static/orders-example.csv) 或上传自编、脱敏的 UTF-8 CSV。每次导入都会创建新任务。当前工作台是同一模拟账户；明细编号在该账户内唯一，重复使用相同明细时会核对原始信息和有效申请。每次最多 200 条。订单号用 O 加数字，明细号用 L 加数字。签收日期填 YYYY-MM-DD，未知可留空；期限按页面业务日计算，默认 2026-12-07，可在启动时用 RETURNS_DEMO_DATE 指定。配置远程模型时，查询会把用户描述发往该服务，部分查询还会附订单快照。

使用示例表时可以说「我想退一个保温杯」，再按实际追问回复「蓝色的保温杯」「宿舍那件」。得到唯一可退商品后，在聊天卡上核对地址、签收日期和明细号，点「确认这件并提交申请」取回申请号。也可以先说「我改退白色保温杯」：旧卡作废，只有最新卡能建单。仅咨询资格时不会生成提交卡。手动办理入口仍可用。

## 从一句话到一张申请

1. **查订单。** 模型提出查询操作和参数。候选工具在当前模拟账户的订单快照中核对品名、颜色、收货地点和签收日期。候选多于一件时，用有差异的字段生成追问，并保留本轮的候选和办理意图。[候选查询](candidate_tool.py)
2. **确认商品。** 用户可补充“学校那件”或改选另一件。后端按任务版本校验操作，改选会使旧的资格检查和确认失效。查询退货资格与授权提交分别处理。[工作台接口](multi_orders.py) · [退货规则](policy.py)
3. **提交和重试。** 后端核对归属、期限、确认版本及重复申请，在 SQLite 事务中写入申请和事件。提交前失败会回滚，提交成功后响应丢失可凭同一请求取回原号。[持久化实现](return_store.py) · [故障恢复测试](tests/test_recovery.py)

## 成对评测

每对任务的用户原话、商品排列和明细号相同，只改变一件商品的一个属性，让匹配数在一件和两件之间变化。前后两版都使用 **Qwen3-1.7B + 成对 SFT 适配器**的贪心输出，改动集中在候选查询及办理意图处理。完整成功要求用户能按实际回复走到提交，事件顺序正确，数据库里只有目标商品的一张申请，重试拿回原号。

| 指标 | 修复前 | 修复后 |
|---|---:|---:|
| 原 24 笔任务完整成功（用于排错及回归） | 6/24 | 24/24 |
| 另取 24 笔新任务完整成功 | 6/24 | **16/24** |
| 新题中，同一对的唯一和双匹配均办成 | 3/12 | 8/12 |
| 新题中，唯一匹配时多问 | 7/12 | 3/12 |
| 新题中，双匹配时问出有效区分线索 | 5/12 | 9/12 |
| 新题中，双匹配时直接猜选 | 0/12 | 0/12 |

在空数据库上复演全部四组结果，或运行单元与接口测试：

```bash
python -B final_eval/paired_repair.py
python -B -m unittest discover -v
```

回放使用保留的 L40 推理记录，每次重新执行工具查询、确认和数据库写入。可以逐笔对照用户原话、模型参数、后端回复和申请结果。[题本](final_eval/blind_pairs_v2.json) · [模型原始输出](final_eval/results/paired-repair-v2/prompts.jsonl) · [修复前轨迹](final_eval/results/paired-repair-v2/fresh-before.json) · [修复后轨迹](final_eval/results/paired-repair-v2/fresh-after.json) · [评测报告](final_eval/修复与新订单对照.md)

### 已知局限

工作台里的多轮对话对同义改写和省略仍然敏感。例如，助手已找到可退的耳机 L1018，此时回答“我要退”可以进入确认，省略主语改说“要退”却可能让助手重新询问商品。后续验收将跨商品和场景使用未见过的等义表达，检查助手能否沿用已经确定的商品和办理意图，同时识别真正的改口或否定。

新题来自 12 对相关的模拟订单，四对的两种情况都未办成。例如“选礼拜四到的那一把”仍会触发笼统追问；“我有个红色保鲜盒要办退货”会被识别为资格咨询。模拟用户只确认期望商品，并在首个不符回合停止，因此后续环节的覆盖取决于前面是否答对。网页绑定演示身份；生产身份认证、真实退款和物流系统均在本项目范围之外。

## 训练实验与代码导航

| 入口 | 内容 |
|---|---|
| [训练前 100 题](hard100/对照报告.md) | 在相同订单上比较 Qwen3-1.7B 学生和 Qwen3-4B 教师的动作与明细 |
| [SFT 与 OPD](distill_v1/训练对照.md) | 在 136 道单步保留题上，原始学生 49 题全对，第一轮 LoRA SFT 为 69 题。相同 30 个提示、397 个动作 token 的继续 SFT 与在线策略蒸馏（OPD）对照分别为 63 和 68 题 |
| [成对训练](pair_v2/成对训练报告.md) | 只改一个订单字段，检查学生能否在“选商品”和“追问”之间切换 |
| [四工具版本封存结果](final_eval/四工具封存结果.md) | 早期简化接口上的 50 笔任务，含规则、教师、学生和训练版本的逐组结果 |
| [API](returns_api.py) · [测试](tests/) | FastAPI 入口，以及退货期限、跨账户归属、改选、并发提交和重启恢复用例 |

仓库包含模拟数据、训练与评分代码、冻结指纹及推理记录。GPU 训练需另备固定版本的基础模型与训练依赖；基础模型和 LoRA 权重单独管理。训练方法与资源用量见[第一轮训练说明](distill_v1/README.md)和[成对训练说明](pair_v2/README.md)。

## 界面许可

多订单页面直接改自 [Tabler 官方 Chat 页面](https://preview.tabler.io/chat.html)，保留侧栏、联系人列表、聊天气泡与输入区结构，将联系人替换为模拟订单明细。获取的上游 HTML 的 SHA-256 为 `9a6744cdf1163a46d8b7d64e6d1dba954d9f1c49d59504ea3bacce9a7883cbe2`。页面使用 [Tabler Core](https://github.com/tabler/tabler) 1.4.0。样式文件随仓库分发，由 FastAPI 直接提供，无需前端构建或外部 CDN。[Tabler MIT 许可证](static/vendor/tabler/LICENSE) · [Bootstrap MIT 许可证](static/vendor/tabler/LICENSE-bootstrap) · [Tabler Icons MIT 许可证](static/vendor/tabler/LICENSE-icons)
