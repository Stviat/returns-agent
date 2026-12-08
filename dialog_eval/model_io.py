"""在 L40 上按行读取工作台发来的 messages，返回学生模型的原始文本。"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lookup_eval"))
from infer import PeftModel, generate, v1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("models", type=Path)
    parser.add_argument("adapter", type=Path)
    args = parser.parse_args()
    v1.args = args
    model, tok = v1.base("student")
    model = PeftModel.from_pretrained(model, args.adapter).eval()
    for line in sys.stdin:
        reply, = generate(model, tok, [json.loads(line)])
        print(json.dumps(reply, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
