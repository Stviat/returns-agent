"""Serve the workbench with the pinned paired-SFT inference worker (local GPU or SSH)."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
from threading import Lock

import uvicorn
from returns_api import create_app

NAME = "Qwen3-1.7B · 成对 SFT"
CHECKPOINT = Path(__file__).parent / "final_eval/results/paired-repair-v2/checkpoint.json"


@contextmanager
def student_process(command):
    worker = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8", bufsize=1)
    try:
        line = worker.stdout.readline()
        if not line:
            raise RuntimeError("学生推理进程未就绪，请检查 SSH 连接和权重路径")
        identity = json.loads(line)
        expected = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
        for field in ("revision", "adapter_sha256", "adapter_config_sha256", "dtype"):
            if identity.get(field) != expected[field]:
                raise ValueError("训练权重或推理配置不匹配：" + field)
        lock = Lock()

        def generate(messages):
            with lock:
                worker.stdin.write(json.dumps(messages, ensure_ascii=True) + "\n")
                worker.stdin.flush()
                answer = worker.stdout.readline()
                if not answer:
                    raise ConnectionError("学生推理连接已断开")
                return json.loads(answer)["raw_output"]

        yield generate
    finally:
        try:
            worker.stdin.close()
        except BrokenPipeError:
            pass
        try:
            worker.wait(timeout=8)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        worker.stdout.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8005)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("worker", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = args.worker[1:] if args.worker[:1] == ["--"] else args.worker
    if not cmd:
        parser.error("请在 -- 后提供 final_eval/worker.py 的本地或 SSH 启动命令")
    with student_process(cmd) as infer:
        app = create_app()
        app.state.student_infer = infer
        app.state.student_name = NAME
        uvicorn.run(app, host=args.host, port=args.port)
