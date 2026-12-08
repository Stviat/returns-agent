"""One frozen checkpoint per process. Only visible messages travel over stdin."""
import hashlib
import json
from pathlib import Path
import sys

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import PeftModel

base=Path(sys.argv[1])
expected_revision=sys.argv[2]
assert (base/"revision.txt").read_text().strip()==expected_revision
tok=AutoTokenizer.from_pretrained(base,local_files_only=True)
model=AutoModelForCausalLM.from_pretrained(base,local_files_only=True,dtype=torch.bfloat16,
                                         device_map={"":0},attn_implementation="sdpa").eval()
fingerprint={"base":base.name,"revision":expected_revision,"dtype":"bf16","gpu":torch.cuda.get_device_name()}
if len(sys.argv)>3:
    adapter=Path(sys.argv[3])
    fingerprint["adapter_sha256"]=hashlib.sha256((adapter/"adapter_model.safetensors").read_bytes()).hexdigest()
    fingerprint["adapter_config_sha256"]=hashlib.sha256((adapter/"adapter_config.json").read_bytes()).hexdigest()
    model=PeftModel.from_pretrained(model,adapter).eval()
print(json.dumps(fingerprint),flush=True)
with torch.inference_mode():
    for line in sys.stdin:
        ids=tok.apply_chat_template(json.loads(line),tokenize=True,return_tensors="pt",return_dict=True,
                                    add_generation_prompt=True,enable_thinking=False).to(model.device)
        length=ids.input_ids.shape[1]
        outputs=model.generate(**ids,do_sample=False,max_new_tokens=128,pad_token_id=tok.eos_token_id)
        new=outputs[0,length:]
        print(json.dumps(dict(raw_output=tok.decode(new,skip_special_tokens=True),
                              prompt_tokens=length,output_tokens=len(new))),flush=True)
