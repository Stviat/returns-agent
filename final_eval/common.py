from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"data_v1"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2),"utf-8")


def verify():
    for name,expected in json.loads((HERE/"freeze.json").read_text("utf-8")).items():
        if digest(ROOT/name)!=expected:
            raise ValueError("冻结文件与记录不一致 "+name)


@contextmanager
def inference(out,command,adapter=None):
    """Persist new prompts immediately. Identical visible messages reuse greedy output."""
    log=out/"prompts.jsonl"
    cache={}
    if log.exists():
        for line in log.read_text("utf-8").splitlines():
            r=json.loads(line)
            cache[json.dumps(r["messages"],ensure_ascii=True)]=r["answer"]
    proc=None
    try:
        if command:
            proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf-8")
            fingerprint=json.loads(proc.stdout.readline())
            if adapter:
                assert fingerprint["adapter_sha256"]==digest(adapter/"adapter_model.safetensors")
                assert fingerprint["adapter_config_sha256"]==digest(adapter/"adapter_config.json")
            else:
                assert "adapter_sha256" not in fingerprint
            meta=out/"checkpoint.json"
            if meta.exists():
                assert json.loads(meta.read_text("utf-8"))==fingerprint
            save(meta,fingerprint)
        def ask(messages):
            key=json.dumps(messages,ensure_ascii=True)
            if key not in cache:
                if proc is None:
                    raise RuntimeError("留存的模型输出缺失")
                proc.stdin.write(key+"\n")
                proc.stdin.flush()
                reply=json.loads(proc.stdout.readline())
                with log.open("a",encoding="utf-8") as f:
                    f.write(json.dumps(dict(messages=messages,answer=reply),ensure_ascii=False)+"\n")
                cache[key]=reply
            return cache[key]
        yield ask
    finally:
        if proc:
            proc.stdin.close()
            proc.wait(timeout=60)
