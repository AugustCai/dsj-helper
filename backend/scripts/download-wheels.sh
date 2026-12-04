#!/usr/bin/env bash
# 在【可联网】的构建机执行：下载 linux/amd64 + cp311 的后端依赖 wheel，供离线镜像安装
# 产物：backend/wheels/*.whl（Dockerfile.api 检测到 wheel 时用 --no-index 离线安装）
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf wheels && mkdir -p wheels
python3 -m pip download -d wheels \
  --timeout 120 --retries 5 \
  -i "${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}" \
  --only-binary=:all: \
  --platform manylinux2014_x86_64 \
  --platform manylinux_2_17_x86_64 \
  --platform manylinux_2_28_x86_64 \
  --python-version 3.11 \
  --implementation cp \
  -r requirements.txt
echo "已下载 $(ls wheels | wc -l) 个 wheel -> backend/wheels/"
