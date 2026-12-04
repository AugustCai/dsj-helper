#!/usr/bin/env bash
# 在【可联网】的构建机执行：安装前端依赖并构建 dist（离线环境无需 node）
set -euo pipefail
cd "$(dirname "$0")/../../web"
npm config set registry "${NPM_REGISTRY:-https://registry.npmmirror.com}"
npm install --no-audit --no-fund
npm run build
echo "产物：web/dist/"
