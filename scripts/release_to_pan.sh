#!/bin/bash
# TGL 发布后度盘链：下载 Release zip → 上传百度网盘 → 创建分享链接
# 用法: ./scripts/release_to_pan.sh <版本号如 0.2.0.0> [分享天数: 0=永久,1,7,30，默认 0（永久）]
# 规矩（TCY 2026-11-30 定；09:27 修订）：分享链接一律永久(0)；提取码用系统自动生成的即可，不改 TCYY
# 依赖: gh（GitHub CLI）、bdpan v3.8.9+（已登录）、baidu-drive skill ≥ v1.7.8
# 产出: 打印分享链接+提取码（贴进论坛帖）；生产目录 /apps/bdpan/TCY-XM-TGL/
# 发布后另发论坛编辑素材两行：①一行概要（详见版本页面）②hxcy_download_panel 面板（url 带 ?pwd=码，code=码）
set -euo pipefail

VER="${1:?用法: release_to_pan.sh <版本号> [分享天数]}"
PERIOD="${2:-0}"
REPO="emilt917-code/TCY-XM-TGL"
SID="$(date +%s)-$(python3 -c 'import secrets; print(secrets.token_hex(3))')"
COMMON=(--agentname "小秘" --session-id "$SID" --auth-flow cli --skill-name baidu-drive --skill-version "1.7.8")

echo "── 1/4 下载 Release zip ──"
TMP="$(mktemp -d)"
gh release download "stable-v$VER" --repo "$REPO" --pattern "TGL-v$VER.zip" --dir "$TMP" --clobber
ls -la "$TMP"

echo "── 2/4 上传百度网盘（落 /apps/bdpan/ 根）──"
bdpan upload "$TMP/TGL-v$VER.zip" "TGL-v$VER.zip" "${COMMON[@]}" \
  --session-input "TGL 发布流程-上传 $VER" --json | grep -E '"status"|"saved_path"|"error"'

echo "── 3/4 移入生产目录（mv 目标=目录语义）──"
bdpan mv "/apps/bdpan/TGL-v$VER.zip" "/apps/bdpan/TCY-XM-TGL" "${COMMON[@]}" \
  --session-input "TGL 发布流程-归位 $VER" --json | grep -E '"status"|"error"'

echo "── 4/4 创建分享链接（有效期 $PERIOD 天）──"
bdpan share "/apps/bdpan/TCY-XM-TGL/TGL-v$VER.zip" --period "$PERIOD" "${COMMON[@]}" \
  --session-input "TGL 发布流程-分享 $VER" --json | grep -E '"link"|"pwd"|"period"|"error"'

echo "── 完成：把上面的 link + pwd 贴进论坛帖 ──"
rm -rf "$TMP"
