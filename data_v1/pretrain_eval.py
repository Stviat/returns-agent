"""同一开发集的两模型训练前评测。复用第 8 步评分与 SQLite 环境。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from baseline import evaluate, summarize
from prepare import HERE, packed, require
from chat_agent import ModelUnavailable, ToolCall, model_messages

MODELS = {"Qwen3-1.7B": "70d244cc86ccca08cf5af4e1e306ecf908b1ad5e",
          "Qwen3-4B": "1cfa9a7208912126459214e8b04321603b3df60c"}
FORMAT = "\n只输出一个含 tool 和 value 的 JSON 对象。"


def run(model_id, source, out):
    import torch
    import transformers
    from transformers import AutoModelForCausalLM, AutoTokenizer

    data = (HERE / "dev.tasks.jsonl").read_bytes()
    manifest = json.loads((HERE / "manifest.json").read_text("utf-8"))
    require(sha256(data).hexdigest() == manifest["sha256"]["dev.tasks.jsonl"], "开发集版本不符")
    cases = [json.loads(line) for line in data.splitlines()]
    repo = "Qwen/" + model_id
    revision = MODELS[model_id]
    location = str(source / model_id) if source else repo
    if source:
        require((Path(location)/"revision.txt").read_text().strip() == revision, "离线快照版本不符")
    tok = AutoTokenizer.from_pretrained(location, revision=revision)
    model = AutoModelForCausalLM.from_pretrained(location, revision=revision, dtype=torch.bfloat16,
                                                 device_map={"": 0}).eval()
    def propose(text, task, history, *, usage):
        messages = model_messages(text, task, history)
        messages[0]["content"] += FORMAT
        inputs = tok.apply_chat_template(messages, tokenize=True, add_generation_prompt=True,
                                         enable_thinking=False, return_tensors="pt",
                                         return_dict=True).to(model.device)
        length = inputs.input_ids.shape[1]
        if length + 128 > 2048:
            raise RuntimeError("输入超出评测上下文")
        with torch.inference_mode():
            ids = model.generate(**inputs, do_sample=False, max_new_tokens=128,
                                 pad_token_id=tok.eos_token_id)[0, length:].tolist()
        raw = tok.decode(ids, skip_special_tokens=True)
        usage.update(raw_output=raw, prompt_tokens=length, output_tokens=len(ids),
                     input_ids_sha256=sha256(packed(inputs.input_ids[0].tolist()).encode()).hexdigest())
        try:
            return ToolCall.model_validate_json(raw).checked(), repo
        except ValueError as exc:
            raise ModelUnavailable("无效的工具调用") from exc

    out.mkdir(parents=True, exist_ok=True)
    result = dict(repo=repo, revision=revision, gpu=torch.cuda.get_device_name(),
                  torch=torch.__version__, transformers=transformers.__version__,
                  dev_sha256=sha256(data).hexdigest(), dtype="bfloat16", max_new_tokens=128,
                  enable_thinking=False, do_sample=False, output_constraint="prompt only",
                  vocab_size=model.config.vocab_size,
                  token_ids_sha256=sha256(json.dumps(tok.get_vocab(), sort_keys=True).encode()).hexdigest(),
                  template_sha256=sha256(tok.chat_template.encode()).hexdigest(), metrics={})
    with (out / "turns.jsonl").open("w", encoding="utf-8") as log:
        for track in ("fixed", "live"):
            batch = []
            for case in cases:
                with TemporaryDirectory() as temp:
                    record = evaluate(case, Path(temp)/"eval.db", repo, track, propose=propose)
                log.write(packed(record) + "\n")
                log.flush()
                batch.append(record)
            metrics = summarize(batch)
            turns = [t for r in batch for t in r["turns"]]
            metrics["invalid"] = sum(t["predicted"] is None for t in turns)
            metrics["cancel_correct"] = sum(t["exact"] for t in turns if t["gold"]["tool"] == "request_cancel")
            if track == "fixed":
                require(len(turns) == manifest["splits"]["dev"]["decisions"], "固定轮次缺失")
                result["fixed_inputs"] = [t["usage"]["input_ids_sha256"] for t in turns]
            else:
                metrics.update(succeeded=sum(r["task_success"] for r in batch),
                               backend_verified=sum(r["failure"] is None for r in batch),
                               blocked=sum(t.get("blocked", False) for t in turns))
            result["metrics"][track] = metrics
            print(repo, track, packed(metrics), flush=True)
    result["peak_allocated_bytes"] = torch.cuda.max_memory_allocated()
    (out / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--models-dir", type=Path, help="经校验的离线快照所在目录；默认从公开仓库加载")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run(args.model, args.models_dir, args.out)
