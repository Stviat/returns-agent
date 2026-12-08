"""在一张 GPU 上依次评测两个离线模型，每题保存原始输出。"""
import argparse
import json
from pathlib import Path

from scenes import HERE, SYSTEM, cases, digest, messages, score

REVISIONS = {"Qwen3-1.7B": "70d244cc86ccca08cf5af4e1e306ecf908b1ad5e",
             "Qwen3-4B": "1cfa9a7208912126459214e8b04321603b3df60c"}


def run(model_name, source, out):
    import torch
    import transformers
    from transformers import AutoModelForCausalLM, AutoTokenizer

    data = (HERE / "dev100.jsonl").read_bytes()
    records = [json.loads(line) for line in data.splitlines()]
    if records != cases():
        raise ValueError("题本与源文件不一致")
    path = source / model_name
    if (path / "revision.txt").read_text().strip() != REVISIONS[model_name]:
        raise ValueError("模型快照不符")
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16, device_map={"": 0},
                                                 local_files_only=True).eval()
    out.mkdir(parents=True, exist_ok=True)
    meta = dict(model=model_name, revision=REVISIONS[model_name], dataset=digest(data),
                prompt=digest(SYSTEM.encode()), evaluator=digest(Path(__file__).read_bytes()),
                scene_code=digest((HERE / "scenes.py").read_bytes()), gpu=torch.cuda.get_device_name(),
                torch=torch.__version__, transformers=transformers.__version__,
                decoding="greedy", thinking=False, max_new_tokens=96, precision="bf16")
    with (out / (model_name + ".jsonl")).open("x", encoding="utf-8") as log:
        for i, case in enumerate(records, 1):
            inp = tok.apply_chat_template(messages(case), tokenize=True, add_generation_prompt=True,
                                          enable_thinking=False, return_tensors="pt", return_dict=True).to(model.device)
            length = inp.input_ids.shape[1]
            with torch.inference_mode():
                gen = model.generate(**inp, do_sample=False, max_new_tokens=96,
                                     pad_token_id=tok.eos_token_id)[0, length:].tolist()
            raw = tok.decode(gen, skip_special_tokens=True).strip()
            pred, correct = score(raw, case)
            record = dict(id=case["id"], prompt_tokens=length, output_tokens=len(gen), raw=raw,
                          input_hash=digest(json.dumps(inp.input_ids[0].tolist()).encode()),
                          predicted=pred, exact=correct)
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
            log.flush()
            if i % 20 == 0:
                print(model_name, i, flush=True)
    (out / (model_name + ".meta.json")).write_text(json.dumps(meta, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=REVISIONS)
    parser.add_argument("model_dir", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.model, args.model_dir, args.out)
