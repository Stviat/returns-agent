"""单步售后决策的 LoRA SFT 与按学生生成前缀蒸馏。每个阶段在独立进程执行。"""
import argparse
import json
import math
from pathlib import Path
import random
import sys
import time

import peft
import torch
import torch.nn.functional as F
import transformers
from peft import LoraConfig, PeftModel, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from hard100.scenes import digest, messages, score

SEED = 12791
MODELS = {"student":("Qwen3-1.7B","70d244cc86ccca08cf5af4e1e306ecf908b1ad5e"),
          "teacher":("Qwen3-4B","1cfa9a7208912126459214e8b04321603b3df60c")}


def dump(obj):
    return json.dumps(obj,ensure_ascii=False)


def lines(path):
    return [json.loads(l) for l in path.read_bytes().splitlines()]


def loadset(name):
    manifest = json.loads((HERE/"manifest.json").read_text())
    path = HERE.parent/"hard100"/"dev100.jsonl" if name=="hard100" else HERE/(name+".jsonl")
    expected = manifest["hard100"] if name=="hard100" else manifest["splits"][name]["sha256"]
    assert digest(path.read_bytes())==expected
    return lines(path)


def base(role):
    name,rev = MODELS[role]
    path = args.models/name
    assert (path/"revision.txt").read_text().strip()==rev
    model = AutoModelForCausalLM.from_pretrained(path,local_files_only=True,dtype=torch.bfloat16,
                                                 device_map={"":0},attn_implementation="sdpa").eval()
    return model, AutoTokenizer.from_pretrained(path,local_files_only=True)


def prompt(tok,c):
    chat = messages(c)
    chat.extend(c.get("continuation", []))
    return tok.apply_chat_template(chat,enable_thinking=False,add_generation_prompt=True,
                                   tokenize=True,return_dict=False)


def pack(tok,cs):
    prompts = [prompt(tok,c) for c in cs]
    width = max(map(len,prompts))
    assert width+96<=4096
    ids = torch.tensor([[tok.pad_token_id]*(width-len(p))+p for p in prompts],device="cuda")
    mask = torch.tensor([[0]*(width-len(p))+[1]*len(p) for p in prompts],device="cuda")
    return ids,mask


@torch.no_grad()
def generate(model,tok,cs,sample=False):
    ids,mask = pack(tok,cs)
    model.eval()
    settings = {"temperature":0.8,"top_p":1.0,"top_k":0} if sample else {}
    output = model.generate(input_ids=ids,attention_mask=mask,do_sample=sample,**settings,
                            max_new_tokens=96,pad_token_id=tok.pad_token_id,use_cache=True)
    acts=[]
    for row in output[:,ids.shape[1]:].tolist():
        if tok.eos_token_id in row:
            row=row[:row.index(tok.eos_token_id)+1]
        acts.append(row)
    return acts


def action_logits(model,tok,cs,acts):
    ids,mask=pack(tok,cs)
    width=max(map(len,acts))
    padded=torch.tensor([a+[tok.pad_token_id]*(width-len(a)) for a in acts],device="cuda")
    valid=torch.tensor([[1]*len(a)+[0]*(width-len(a)) for a in acts],device="cuda")
    mask=torch.cat([mask,valid],dim=1)
    pos=(mask.cumsum(dim=1)-1).clamp_min(0)
    output=model(input_ids=torch.cat([ids,padded],dim=1),attention_mask=mask,position_ids=pos,
                 use_cache=False,logits_to_keep=width+1)
    return output.logits[:,:-1].float(),padded,valid.bool()


def gold_tokens(tok,cs):
    return [tok.encode(dump(c["gold"]),add_special_tokens=False)+[tok.eos_token_id] for c in cs]


def student(checkpoint=None):
    model,tok=base("student")
    if checkpoint:
        model=PeftModel.from_pretrained(model,args.out/checkpoint,is_trainable=True)
    else:
        model=get_peft_model(model,LoraConfig(task_type="CAUSAL_LM",r=8,lora_alpha=16,lora_dropout=0.0,
                                              target_modules=["q_proj","v_proj"]))
    return model,tok


def fit(stage):
    initial = stage in {"sft","smoke"}
    model,tok=student(None if initial else "sft")
    teacher=None
    if stage=="opd":
        teacher,teacher_tok=base("teacher")
        teacher.requires_grad_(False)
        assert teacher_tok.get_vocab()==tok.get_vocab() and teacher_tok.chat_template==tok.chat_template
    rows=loadset("train" if initial else "guide")
    if initial:
        random.Random(SEED).shuffle(rows)
        if stage=="smoke":
            rows=rows[:8]
    else:
        accepted={r["id"] for r in lines(args.out/"gate.jsonl") if r["exact"]}
        rows=[c for c in rows if c["id"] in accepted]
        random.Random(SEED+1).shuffle(rows)
        if not rows:
            raise ValueError("没有通过核对的教师样本")
    params=[p for p in model.parameters() if p.requires_grad]
    opt=torch.optim.AdamW(params,lr=0.00015 if initial else 0.00005,weight_decay=0)
    budget={} if stage!="control" else {r["id"]:r["tokens"] for r in lines(args.out/"opd-rollouts.jsonl")}
    trace=[]
    start=time.monotonic()
    total=0
    with (args.out/(stage+"-loss.jsonl")).open("x") as log:
        for offset in range(0,len(rows),4):
            cs=rows[offset:offset+4]
            gold=gold_tokens(tok,cs)
            if stage=="opd":
                draws=generate(model,tok,cs,sample=True)
                # 两个分支各自使用相同数量的有监督 token。KL 只在学生实际访问的前缀上计算。
                acts=[a[:min(len(a),len(g))] for a,g in zip(draws,gold)]
                for c,a,full in zip(cs,acts,draws):
                    trace.append(dict(id=c["id"],tokens=len(a),student=tok.decode(full,skip_special_tokens=True)))
                with torch.no_grad():
                    tlog,_,_=action_logits(teacher,tok,cs,acts)
            elif stage=="control":
                acts=[g[:budget[c["id"]]] for c,g in zip(cs,gold)]
            else:
                acts=gold
            model.train()
            logits,labels,valid=action_logits(model,tok,cs,acts)
            if stage=="opd":
                loss=F.kl_div(logits[valid].log_softmax(-1),tlog[valid].softmax(-1),reduction="batchmean")
            else:
                loss=F.cross_entropy(logits[valid],labels[valid])
            opt.zero_grad(set_to_none=True)
            loss.backward()
            grad=float(torch.nn.utils.clip_grad_norm_(params,1.0,error_if_nonfinite=True))
            assert grad>0 and math.isfinite(loss.item())
            opt.step()
            total+=sum(map(len,acts))
            log.write(dump(dict(step=offset//4+1,loss=loss.item(),grad=grad,tokens=total))+"\n")
            if offset%80==0:
                print(stage,offset,len(rows),round(loss.item(),4),flush=True)
    model.save_pretrained(args.out/stage)
    if stage=="opd":
        (args.out/"opd-rollouts.jsonl").write_text("".join(dump(r)+"\n" for r in trace),"utf-8")
    if stage=="smoke":
        before=generate(model,tok,rows[:2])
        del opt,model
        loaded,_=student("smoke")
        assert generate(loaded,tok,rows[:2])==before
    meta=dict(stage=stage,rows=len(rows),steps=math.ceil(len(rows)/4),action_tokens=total,
              seconds=time.monotonic()-start,trainable=sum(p.numel() for p in params),
              peak_gib=torch.cuda.max_memory_allocated()/2**30,peft=peft.__version__,torch=torch.__version__,
              transformers=transformers.__version__,gpu=torch.cuda.get_device_name(),seed=SEED)
    (args.out/(stage+".json")).write_text(dump(meta),"utf-8")
    print(dump(meta),flush=True)


def evaluate(stage):
    model,tok=base("teacher" if stage=="gate" else "student")
    if stage not in {"raw","gate"}:
        model=PeftModel.from_pretrained(model,args.out/stage).eval()
    splits=["guide"] if stage=="gate" else ["hard100","held"]
    for split in splits:
        rows=loadset(split)
        name="gate" if stage=="gate" else stage+"-"+split
        with (args.out/(name+".jsonl")).open("x",encoding="utf-8") as f:
            for i in range(0,len(rows),8):
                cs=rows[i:i+8]
                for c,act in zip(cs,generate(model,tok,cs)):
                    raw=tok.decode(act,skip_special_tokens=True).strip()
                    pred,exact=score(raw,c)
                    f.write(dump(dict(id=c["id"],raw=raw,pred=pred,exact=exact,gold=c["gold"]))+"\n")
        print("scored",name,len(rows),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("command",choices=["train","eval"])
    p.add_argument("stage")
    p.add_argument("models",type=Path)
    p.add_argument("out",type=Path)
    args=p.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    torch.manual_seed(SEED)
    (fit if args.command=="train" else evaluate)(args.stage)
