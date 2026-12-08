"""从 v1 SFT 继续训练，只在最终动作上计算损失，原样重载后配对评测。"""
import argparse
import json
from pathlib import Path
import random
import sys
import time

import torch
import torch.nn.functional as F
from peft import PeftModel

from data import HERE, ROOT, records, fingerprint
sys.path.insert(0,str(ROOT))
from distill_v1 import experiment as v1
from hard100.scenes import score

SEED=85217


def load(split):
    path=HERE/(split+".jsonl")
    meta=json.loads((HERE/"manifest.json").read_text())[split]
    assert fingerprint(path)==meta["sha256"]
    return records(path)


def train(model,tok,out):
    rng=random.Random(SEED)
    rows=load("train")
    pairs=[rows[i:i+3] for i in range(0,len(rows),3)]
    rng.shuffle(pairs)
    replay=rng.sample(v1.loadset("train"),len(pairs))
    opt=torch.optim.AdamW([p for p in model.parameters() if p.requires_grad],lr=0.00012,weight_decay=0)
    model.train()
    start=time.monotonic()
    with (out/"training.jsonl").open("x") as log:
        for step,(triple,other) in enumerate(zip(pairs,replay),1):
            cs=[*triple,other]
            rng.shuffle(cs)
            acts=v1.gold_tokens(tok,cs)
            logits,labels,valid=v1.action_logits(model,tok,cs,acts)
            losses=F.cross_entropy(logits.transpose(1,2),labels,reduction="none")
            weight=valid.float()
            for j,c in enumerate(cs):
                if "pair" not in c:
                    continue
                # 找到 select 与 clarify 首个不同 token，给这个决定额外监督。
                opposite={"action":"clarify","item":""} if c["gold"]["action"]=="select" else {"action":"select","item":"L0000"}
                alt=tok.encode(v1.dump(opposite),add_special_tokens=False)
                k=next(i for i,(x,y) in enumerate(zip(acts[j],alt)) if x!=y)
                weight[j,k]+=3
            loss=(losses*weight).sum()/weight.sum()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            norm=torch.nn.utils.clip_grad_norm_(model.parameters(),1.0,error_if_nonfinite=True)
            opt.step()
            log.write(json.dumps(dict(step=step,loss=loss.item(),grad=norm.item()))+"\n")
            if step%40==0:
                print("train",step,len(pairs),flush=True)
    model.save_pretrained(out/"adapter")
    print("training seconds",time.monotonic()-start,flush=True)


def evaluate(model,tok,out,stage):
    for split,rows in [("pairs",load("test")),("hard100",v1.loadset("hard100")),("oldheld",v1.loadset("held"))]:
        with (out/f"{stage}-{split}.jsonl").open("x",encoding="utf-8") as f:
            for i in range(0,len(rows),8):
                cs=rows[i:i+8]
                for c,ids in zip(cs,v1.generate(model,tok,cs)):
                    raw=tok.decode(ids,skip_special_tokens=True).strip()
                    pred,exact=score(raw,c)
                    f.write(v1.dump(dict(id=c["id"],raw=raw,pred=pred,exact=exact))+"\n")
        print(stage,split,len(rows),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    for key in ["models","first_adapter","out"]:
        parser.add_argument(key,type=Path)
    args=parser.parse_args()
    v1.args=args
    args.out.mkdir(parents=True,exist_ok=False)
    torch.manual_seed(SEED)
    model,tok=v1.base("student")
    model=PeftModel.from_pretrained(model,args.first_adapter,is_trainable=True)
    evaluate(model,tok,args.out,"v1")
    train(model,tok,args.out)
    del model
    torch.cuda.empty_cache()
    model,tok=v1.base("student")
    model=PeftModel.from_pretrained(model,args.out/"adapter")
    evaluate(model,tok,args.out,"v2")
