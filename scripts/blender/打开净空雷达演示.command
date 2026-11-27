#!/bin/zsh
set -eu
lidar_project_root="$(cd -- "$(dirname -- "$0")/../.." && pwd)"
WFRL_BLENDER_BIN="${WFRL_BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
if [[ ! -x "$WFRL_BLENDER_BIN" ]]; then
  print -u2 '未找到 Blender；请用 WFRL_BLENDER_BIN 指定可执行文件。'
  exit 1
fi
exec "$WFRL_BLENDER_BIN" --factory-startup \
  --python "$lidar_project_root/scripts/blender/open_clearance_demo.py"
