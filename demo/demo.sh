#!/usr/bin/env bash
# =============================================================================
# 维修手册译审稿交接服务 —— API 演示
# 演示主线：
#   1. 录入新版条目（含已译/空白）与两份旧审稿
#   2. 生成内容固定的 JSON 交接包，查看 retained / prefilled / 缺译 / 分歧 分类
#   3. 下载前复核通过，拿到交接包
#   4. 撤回一份审稿：余下审稿仍能唯一确认 -> 照常下载
#   5. 撤回最后一份支持审稿 -> 整包停发并列出受影响条目
#   6. 恢复审稿后重新放行；再演示“新审稿与包内译文不符”导致的停发
# 依赖：bash、curl、jq。可用 BASE_URL=http://host:8000 demo.sh 指向远端服务。
# =============================================================================
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
CURL=(curl -sS)
PASS=0; FAIL=0

c() { printf '\n\033[1;36m━━ %s\033[0m\n' "$*"; }
ok() { printf '  \033[1;32m✓\033[0m %s\n' "$*"; PASS=$((PASS+1)); }
bad() { printf '  \033[1;31m✗ %s\033[0m\n' "$*"; FAIL=$((FAIL+1)); }
# 带 HTTP 状态码的请求：http_call <METHOD> <PATH> [JSON_BODY] -> 全局 BODY / STATUS
# 注意：不使用 --fail，409 等业务错误也要取回 body 供断言
http_call() {
  local method="$1" path="$2" body="${3:-}"
  local tmp; tmp="$(mktemp)"
  if [[ -n "$body" ]]; then
    STATUS="$("${CURL[@]}" -o "$tmp" -w '%{http_code}' -X "$method" \
      -H 'Content-Type: application/json' -d "$body" "$BASE_URL$path")"
  else
    STATUS="$("${CURL[@]}" -o "$tmp" -w '%{http_code}' -X "$method" "$BASE_URL$path")"
  fi
  BODY="$(cat "$tmp")"; rm -f "$tmp"
}
assert_status() { [[ "$STATUS" == "$1" ]] && ok "HTTP $1" || bad "期望 $1 实际 $STATUS: $BODY"; }
jqget() { jq -r "$@" <<<"$BODY"; }

c "0. 健康检查"
http_call GET /health
assert_status 200
jqget '.status' | grep -qx ok && ok "服务在线" || bad "健康检查异常"

c "1. 录入新版手册条目（6 条：1 条已带译文，5 条空白）"
http_call POST /entries '{
  "entries": [
    {"entry_no":"E01","manual_no":"M-X1","chapter":"CH3","source_text":"Disconnect the battery.","translation":"断开蓄电池。"},
    {"entry_no":"E02","manual_no":"M-X1","chapter":"CH3","source_text":"Remove the retaining bolts.","translation":""},
    {"entry_no":"E03","manual_no":"M-X1","chapter":"CH4","source_text":"Inspect the gasket for wear.","translation":""},
    {"entry_no":"E04","manual_no":"M-X1","chapter":"CH4","source_text":"Torque the fitting to 25 Nm.","translation":""},
    {"entry_no":"E05","manual_no":"M-X1","chapter":"CH5","source_text":"Replace the fuel filter.","translation":""},
    {"entry_no":"E06","manual_no":"M-X1","chapter":"CH5","source_text":"Bleed the hydraulic system.","translation":""}
  ]
}'
assert_status 201
ok "已收录条目数：$(jqget 'length')"

c "2. 录入旧审稿 MS-A 与 MS-B（MS-A 含一条空译文，应被忽略）"
http_call POST /manuscripts '{
  "manuscript_no":"MS-A","note":"2018 版旧手册审稿",
  "items":[
    {"manual_no":"M-X1","chapter":"CH3","source_text":"Remove the retaining bolts.","translation":"拆下固定螺栓。"},
    {"manual_no":"M-X1","chapter":"CH4","source_text":"Inspect the gasket for wear.","translation":"检查垫片是否磨损。"},
    {"manual_no":"M-X1","chapter":"CH4","source_text":"Torque the fitting to 25 Nm.","translation":"将接头拧紧至 25 牛·米。"},
    {"manual_no":"M-X1","chapter":"CH5","source_text":"Bleed the hydraulic system.","translation":""}
  ]}'
assert_status 201
ok "MS-A 有效记录：$(jqget '.item_count') 条，忽略空译文：$(jqget '.skipped_blank_items') 条"

http_call POST /manuscripts '{
  "manuscript_no":"MS-B","note":"2021 版修订审稿",
  "items":[
    {"manual_no":"M-X1","chapter":"CH3","source_text":"Remove the retaining bolts.","translation":"拆下固定螺栓。"},
    {"manual_no":"M-X1","chapter":"CH4","source_text":"Torque the fitting to 25 Nm.","translation":"把接头扭矩调到 25 Nm。"}
  ]}'
assert_status 201

c "3. 生成交接包（快照即刻固定）"
http_call POST /packages
assert_status 201
PKG="$(jqget '.package_no')"
ok "包号：$PKG"
jq -e '.retained_count==1 and .prefilled_count==2 and .missing_count==2 and .conflict_count==1' <<<"$BODY" >/dev/null \
  && ok "分类计数正确：照留 1 / 预填 2 / 缺译 2 / 分歧 1" || bad "分类计数异常: $BODY"

http_call GET "/packages/$PKG"
assert_status 200
echo "    条目分类："
jq -r '.[] | "      - \(.entry_no) [\(.status)] \(.translation // "")"' \
  < <(jqget '.items') | sed 's/\[prefilled\]/[预填]/;s/\[retained\]/[照留]/;s/\[missing_translation\]/[缺译]/;s/\[conflicting_translation\]/[分歧]/'
jq -e '.items[] | select(.entry_no=="E04") | (.distinct_translations|length)==2' <<<"$BODY" >/dev/null \
  && ok "E04 存在两种分歧译法，已标明且不预填" || bad "E04 分歧判定异常"

c "4. 首次下载：现行审稿复核通过"
http_call GET "/packages/$PKG/download"
assert_status 200
ok "拿到交接包，共 $(jqget '.items | length') 个条目"

c "5. 撤回 MS-B：E02 还有 MS-A 支持，仍可唯一确认，照常下载"
http_call POST /manuscripts/MS-B/withdraw
assert_status 200
echo "    撤稿影响：受影响预填项=$(jqget -c '.affected_package_prefills') 仍确认=$(jqget -c '.still_confirmed') 无法确认=$(jqget -c '.now_unconfirmable')"
http_call GET "/packages/$PKG/download"
assert_status 200
ok "撤稿后下载照常放行"

c "6. 再撤回 MS-A：E03 失去唯一支持审稿，整包停发"
http_call POST /manuscripts/MS-A/withdraw
assert_status 200
echo "    撤稿影响：无法确认=$(jqget -c '.now_unconfirmable')"
http_call GET "/packages/$PKG/download"
[[ "$STATUS" == "409" ]] && ok "HTTP 409 整包停发" || bad "期望 409 实际 $STATUS"
echo "    受影响条目："
jq -r '.blocked_items[] | "      - \(.entry_no) 原因=\(.reason) 包内译文=\"\(.package_translation)\" 现行译法=\(.current_translations)"' <<<"$BODY"
jq -e '.blocked_items | any(.entry_no=="E03" and .reason=="not_unique")' <<<"$BODY" >/dev/null \
  && ok "E03 被标记为 not_unique（无有效唯一译法）" || bad "停发条目清单异常"

c "7. 恢复 MS-A：复核重新通过"
http_call POST /manuscripts/MS-A/reinstate
assert_status 200
http_call GET "/packages/$PKG/download"
assert_status 200
ok "恢复审稿后放行"

c "8. 录入分歧新审稿 MS-D：E02 译法不再唯一，再次停发；撤回 MS-D 后恢复"
http_call POST /manuscripts '{
  "manuscript_no":"MS-D","note":"外部供应商新译法",
  "items":[{"manual_no":"M-X1","chapter":"CH3","source_text":"Remove the retaining bolts.","translation":"卸下锁紧螺栓。"}]}'
assert_status 201
http_call GET "/packages/$PKG/download"
[[ "$STATUS" == "409" ]] && ok "HTTP 409 整包停发" || bad "期望 409 实际 $STATUS"
jq -r '.blocked_items[] | "      - \(.entry_no) 原因=\(.reason) 现行译法=\(.current_translations)"' <<<"$BODY"
http_call POST /manuscripts/MS-D/withdraw
assert_status 200
http_call GET "/packages/$PKG/download"
assert_status 200
ok "撤回分歧稿后重新放行"

c "9. 验证包内容始终固定（撤稿/新稿均未改写快照）"
http_call GET "/packages/$PKG"
assert_status 200
jq -e '.items[] | select(.entry_no=="E02") | .translation=="拆下固定螺栓。"' <<<"$BODY" >/dev/null \
  && ok "快照中 E02 预填译文保持不变" || bad "快照被意外修改"

printf '\n\033[1m演示结束：%d 通过，%d 失败\033[0m\n' "$PASS" "$FAIL"
exit "$FAIL"
