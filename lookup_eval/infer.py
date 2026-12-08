"""相同 v2 适配器在同一批任务上直答与调用候选工具。"""
import argparse
import json
from pathlib import Path
import sys

import torch
from peft import PeftModel

from build import HERE,ROOT,read
sys.path.insert(0,str(ROOT))
from candidate_tool import extraction_messages,legacy_result,resolve
from distill_v1 import experiment as v1
from hard100.scenes import messages,score


@torch.inference_mode()
def generate(model,tok,chats):
    inputs=tok.apply_chat_template(chats,tokenize=True,return_dict=True,return_tensors="pt",padding=True,
                                   add_generation_prompt=True,enable_thinking=False).to(model.device)
    gen=model.generate(**inputs,do_sample=False,max_new_tokens=128,pad_token_id=tok.pad_token_id)
    return tok.batch_decode(gen[:,inputs.input_ids.shape[1]:],skip_special_tokens=True)


def run():
    parser=argparse.ArgumentParser()
    for key in ("models","adapter","out"):
        parser.add_argument(key,type=Path)
    parser.add_argument("--splits",nargs="+",choices=["regression","fresh","identifiers","product_names","addresses"],default=["regression","fresh"])
    args=parser.parse_args()
    v1.args=args
    model,tok=v1.base("student")
    model=PeftModel.from_pretrained(model,args.adapter).eval()
    tok.padding_side="left"
    args.out.mkdir(exist_ok=False)
    for split in args.splits:
        cases=read(HERE/(split+".jsonl"))
        with (args.out/(split+".jsonl")).open("x",encoding="utf-8") as log:
            for offset in range(0,len(cases),8):
                batch=cases[offset:offset+8]
                direct=generate(model,tok,[messages(c) for c in batch])
                calls=generate(model,tok,[extraction_messages(c["user"]) for c in batch])
                for c,raw,call in zip(batch,direct,calls):
                    before,_=score(raw,c)
                    after=resolve(call,c["state"],c["user"])
                    if after is None:
                        after=legacy_result(before,c["state"],c["user"]) if before else {"action":"invalid","item":""}
                    log.write(json.dumps(dict(id=c["id"],direct_raw=raw,tool_raw=call,before=before,after=after),
                                         ensure_ascii=False)+"\n")
        print(split,len(cases),flush=True)


if __name__=="__main__":
    run()
