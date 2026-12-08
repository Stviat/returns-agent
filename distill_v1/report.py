"""从原始生成结果独立重算指标，按账号配对检查澄清边界。"""
import json
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from hard100.scenes import digest, score


def read(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def evaluate(out,stage,split,cases):
    rows=read(out/(stage+"-"+split+".jsonl"))
    assert [r["id"] for r in rows]==[c["id"] for c in cases]
    for r,c in zip(rows,cases):
        assert r["gold"]==c["gold"] and score(r["raw"],c)==(r["pred"],r["exact"])
    asks=[r for r in rows if r["gold"]["action"]=="clarify"]
    picks=[r for r in rows if r["gold"]["action"]=="select"]
    def predicted(r):
        return (r["pred"] or {}).get("action")
    return rows,dict(correct=sum(r["exact"] for r in rows),total=len(rows),asks=len(asks),
                     asked=sum(r["exact"] for r in asks),guessed=sum(predicted(r)=="select" for r in asks),
                     picks=len(picks),overasked=sum(predicted(r)=="clarify" for r in picks),
                     exact_select=sum(r["exact"] for r in picks))


def main():
    out=HERE/"results"
    manifest=json.loads((HERE/"manifest.json").read_text())
    for split,m in manifest["splits"].items():
        assert digest((HERE/(split+".jsonl")).read_bytes())==m["sha256"]
    dev=HERE.parent/"hard100"/"dev100.jsonl"
    assert digest(dev.read_bytes())==manifest["hard100"]
    gate=read(out/"gate.jsonl")
    guides=read(HERE/"guide.jsonl")
    assert [r["id"] for r in gate]==[c["id"] for c in guides]
    for r,c in zip(gate,guides):
        assert r["gold"]==c["gold"] and score(r["raw"],c)==(r["pred"],r["exact"])
    accepted={r["id"] for r in gate if r["exact"]}
    rollouts=read(out/"opd-rollouts.jsonl")
    assert {r["id"] for r in rollouts}==accepted and len(rollouts)==len(accepted)
    meta={s:json.loads((out/(s+".json")).read_text()) for s in ["sft","control","opd"]}
    assert meta["control"]["action_tokens"]==meta["opd"]["action_tokens"]==sum(r["tokens"] for r in rollouts)
    assert meta["control"]["rows"]==meta["opd"]["rows"]==len(accepted)
    summary=["# 售后学生模型第一轮训练", "",
             "Qwen3-1.7B 用 408 道独立构造的训练题做一轮 LoRA SFT。仅更新 q_proj、v_proj 的适配器，"
             "秩 8，alpha 16，批量 4，学习率 0.00015。提示词和填充均不参与损失。", "",
             f"另给 Qwen3-4B 80 道定位与追问题，按动作和商品双重校验，通过 {len(accepted)} 道。"
             f"从同一 SFT 检查点出发，两支使用相同的 {len(accepted)} 个提示、顺序、更新次数和 "
             f"{meta['opd']['action_tokens']} 个动作 token，学习率 0.00005。继续 SFT 学参考标签；"
             "OPD 在学生当时采样的动作前缀上匹配冻结教师的下一 token 分布。每个批次更新后再为下一批采样。", "",
             "为匹配预算，两支均按每题参考答案与学生生成长度的较小值截取。OPD 的每题只生成一个决策，"
             "没有继续与工具交互或展开多轮对话。教师预筛选只验证了其贪心输出，无法保证所有学生前缀上的教师分布正确。",""]
    metrics={}
    for action,meaning in [("select","应定位到具体商品"),("clarify","应向用户追问")]:
        group=[r for r in gate if r["gold"]["action"]==action]
        summary.append(f"- 教师在{meaning}的训练题中通过 {sum(r['exact'] for r in group)}/{len(group)} 道。")
    summary.append("")
    stages=["raw","sft","control","opd"]
    names=["原始学生","SFT","继续 SFT","SFT + OPD"]
    for split,path,title in [("hard100",dev,"原困难开发集"),("held",HERE/"held.jsonl","独立保留集")]:
        cases=read(path)
        summary += ["## "+title,"","|模型|动作和明细全对|该追问且问对|该追问却选商品|应选中却追问|应选中且全对|",
                    "|---|---:|---:|---:|---:|---:|"]
        runs={}
        metrics[split]={}
        for stage,name in zip(stages,names):
            rows,m=evaluate(out,stage,split,cases)
            runs[stage]=rows
            metrics[split][stage]=m
            summary.append("|"+name+"|{correct}/{total}|{asked}/{asks}|{guessed}/{asks}|{overasked}/{picks}|{exact_select}/{picks}|".format(**m))
        gain=[a["id"] for a,b in zip(runs["opd"],runs["control"]) if a["exact"] and not b["exact"]]
        loss=[a["id"] for a,b in zip(runs["opd"],runs["control"]) if not a["exact"] and b["exact"]]
        summary += ["",f"OPD 相对继续 SFT 答对了对方做错的 {len(gain)} 题，同时答错了对方做对的 {len(loss)} 题。",""]
        if split=="held":
            for s,name in zip(stages,names):
                byid={r["id"]:r for r in runs[s]}
                both=sum(byid[f"held-{i:02}-one"]["exact"] and byid[f"held-{i:02}-two"]["exact"] for i in range(8))
                summary.append(f"- {name} 在相同话术的唯一匹配与双匹配题上，两题同时答对 {both}/8 组。")
            summary.append("")
    summary+=["## 解释范围","","保留集 136 题来自 8 个新模拟账户，话术独立，包含同账户的相关变体。原困难开发集则有更多手写表达。"
              "固定一次随机种子，两个评测集均使用同批量的贪心解码。同一模型的分批推理和早期逐条推理可能出现细小差异。"
              "所有数字均为结构化单步决策；多轮真实任务和对话措辞质量需另外验收。","","## 训练资源","",
              "|训练阶段|优化步数|动作 token|训练阶段秒数|峰值已分配显存 GiB|","|---|---:|---:|---:|---:|"]
    for s in ["sft","control","opd"]:
        m=meta[s]
        summary.append(f"|{s}|{m['steps']}|{m['action_tokens']}|{m['seconds']:.1f}|{m['peak_gib']:.2f}|")
    (HERE/"训练对照.md").write_text("\n".join(summary)+"\n","utf-8")
    (HERE/"metrics.json").write_text(json.dumps(metrics,indent=2),"utf-8")
    print("\n".join(summary))


if __name__=="__main__":
    main()
