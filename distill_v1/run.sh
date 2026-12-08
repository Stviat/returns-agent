#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
models="${1:?模型根目录}"
out="${2:?新的实验结果目录}"
python_bin="${PYTHON_BIN:-python}"
for stage in 'train smoke' 'train sft' 'eval gate' 'train opd' 'train control' 'eval raw' 'eval sft' 'eval control' 'eval opd'; do
  read -r command branch <<< "$stage"
  "$python_bin" -B distill_v1/experiment.py "$command" "$branch" "$models" "$out"
done
