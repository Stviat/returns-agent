"""Fresh inference through the API/SQLite task scorer. Never reuse prompt outputs."""
import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import time
from tempfile import TemporaryDirectory
from unittest.mock import patch
from blind_pairs import trial
from common import ROOT,HERE,digest,save


@contextmanager
def fresh_inference(out,command,expected):
    with (out/"worker.stderr.log").open("x",encoding="utf-8") as errors, \
         (out/"prompts.jsonl").open("x",encoding="utf-8") as log:
        proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=errors,
                              text=True,encoding="utf-8")
        count=0
        try:
            first=proc.stdout.readline()
            if not first:raise RuntimeError("worker_startup_failed_see_stderr")
            fingerprint=json.loads(first)
            if fingerprint!=expected:raise ValueError("checkpoint_mismatch")
            save(out/"checkpoint.json",fingerprint)
            def ask(messages):
                nonlocal count
                started=time.perf_counter()
                proc.stdin.write(json.dumps(messages,ensure_ascii=True)+"\n");proc.stdin.flush()
                line=proc.stdout.readline()
                if not line:raise RuntimeError("worker_stopped")
                answer=json.loads(line)
                count+=1
                row=dict(call=count,messages=messages,answer=answer,seconds=time.perf_counter()-started,
                         cache_hit=False)
                log.write(json.dumps(row,ensure_ascii=False)+"\n");log.flush()
                return answer
            yield ask
        finally:
            if proc.stdin:proc.stdin.close()
            try:proc.wait(timeout=30)
            except subprocess.TimeoutExpired:proc.terminate();proc.wait(timeout=10)


async def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    p.add_argument("--cases",nargs="+",type=Path,required=True)
    p.add_argument("--repeats",type=int,default=2)
    p.add_argument("--checkpoint",type=Path,default=HERE/"results/paired-repair-v2/checkpoint.json")
    p.add_argument("--command",nargs=argparse.REMAINDER,required=True)
    args=p.parse_args()
    if not 1<=args.repeats<=3 or not args.command:p.error("invalid repeat count or worker command")
    groups=[(path,json.loads(path.read_text(encoding="utf-8"))) for path in args.cases]
    args.output.mkdir(parents=True,exist_ok=False)
    save(args.output/"provenance.json",dict(repeats=args.repeats,fresh_inference=True,
        datasets={path.name:digest(path) for path,_ in groups},
        source_sha256={name:digest(ROOT/name) for name in ("multi_orders.py","candidate_tool.py",
            "return_intent.py","grounded_language.py","return_store.py","final_eval/blind_pairs.py","final_eval/live_reliability.py")},
        note="Paired fixtures are dependent. Previously seen regression cases are not held-out model accuracy."))
    expected=json.loads(args.checkpoint.read_text(encoding="utf-8"))
    with fresh_inference(args.output,args.command,expected) as ask, \
         patch.dict(os.environ,RETURNS_DEMO_DATE="2029-04-16"), \
         patch("multi_orders.model_name",return_value="paired"), \
         (args.output/"tasks.jsonl").open("x",encoding="utf-8") as dest:
        for repeat in range(1,args.repeats+1):
            for path,cases in groups:
                for case in cases:
                    for arm in ("unique","double"):
                        with TemporaryDirectory() as folder:
                            result=await trial(case,arm,Path(folder)/"case.db",ask)
                        result.update(repeat=repeat,dataset=path.name)
                        dest.write(json.dumps(result,ensure_ascii=False)+"\n");dest.flush()
                        print(path.name,repeat,case["pair"],arm,result["success"],result.get("failure",""),flush=True)


if __name__=="__main__":asyncio.run(main())
