# 스킬 호출 순서(oia 입구·활성 라우팅) 남은 단계 판정과 안내 문구를 만드는 공용 라이브러리
# source 해서 쓴다. 출력 함수는 항상 return 0 이며 실패 시 빈 출력이다.

# 나노초 mtime 을 정수로 출력한다(없거나 실패하면 rc 1).
_so_mt() {
  local v
  v=$(stat -c %.9Y "$1" 2>/dev/null) || return 1
  v="${v/./}"
  [[ "$v" =~ ^[0-9]+$ ]] || return 1
  printf '%s' "$v"
}

# [OIA-HYBRID] 전문 적재 표식 유효 판정(게이트의 full_valid 와 같은 뜻). SKILL.md 는 이 lib 위치 기준 ../../skills/oia/SKILL.md 다.
_so_full_valid() {
  local _f="$1/oia_full_loaded" _r="$1/oia_ctx_reset" _sk
  [[ -f "$_f" && ! -L "$_f" ]] || return 1
  _sk=$(realpath -e -- "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/../../skills/oia/SKILL.md" 2>/dev/null) || return 1
  [[ -n "$_sk" && -f "$_sk" && "$_f" -nt "$_sk" ]] || return 1
  if [[ -e "$_r" || -L "$_r" ]]; then
    [[ -f "$_r" && ! -L "$_r" && "$_f" -nt "$_r" ]] || return 1
  fi
  return 0
}

# 단계 하나(required 대 invoked)가 남았는지 판정한다. rc 0=남음 1=충족/요구없음 2=판정 불가.
_so_step_pending() {
  local sdir="$1" req_n="$2" prf_n="$3" req prf
  [[ -e "${sdir}/${req_n}" ]] || return 1
  req=$(_so_mt "${sdir}/${req_n}") || return 2
  prf=$(_so_mt "${sdir}/${prf_n}") || prf=0
  # [OIA-DUAL] $4 = 같은 단계의 신 증표 이름(선택). 구·신 중 늦은 쪽으로 판정한다.
  if [[ -n "${4:-}" ]]; then
    local prf2
    prf2=$(_so_mt "${sdir}/$4") || prf2=0
    if (( prf2 > prf )); then prf=$prf2; fi
  fi
  # [OIA-HYBRID] $5 = 같은 단계의 경량 증표 이름(선택). 일반 파일·비링크이고 전문 적재 표식이 유효할 때만 인정한다.
  if [[ -n "${5:-}" && -f "${sdir}/$5" && ! -L "${sdir}/$5" ]] && _so_full_valid "$sdir"; then
    local prf3
    prf3=$(_so_mt "${sdir}/$5") || prf3=0
    if (( prf3 > prf )); then prf=$prf3; fi
  fi
  (( prf < req )) && return 0
  return 1
}

# 남은 단계를 출력한다("oia" | "").
# 입구 단계(ointaug_required 대 ointaug_invoked·oia_invoked)와 활성 라우팅 단계(oi_required 대 oi_invoked)는
# 둘 다 Skill('oia') 1회로 충족된다(PostToolUse 가 활성 상태에서 oi_invoked 를 함께 쓴다). 그래서 토큰은 oia 하나로 합친다.
# 마커 파일명은 바꾸지 않는다(TODO-059 ① 은 G7·G8 뒤).
skill_order_pending() {
  local sdir="$1"
  [[ -n "$sdir" && -d "$sdir" ]] || return 0
  if _so_step_pending "$sdir" ointaug_required ointaug_invoked oia_invoked oia_lite_invoked || _so_step_pending "$sdir" oi_required oi_invoked; then
    printf '%s' "oia"
  fi
  return 0
}

# 토큰을 안내용 Skill 호출 문자열로 바꾼다.
_so_skill_call() {
  printf "Skill('%s')" "$1"
}

# 남은 순서 안내 1줄을 출력한다. 남은 단계가 없으면 빈 출력.
skill_order_hint() {
  local sdir="$1" target="$2" pend first chain="" s
  pend=$(skill_order_pending "$sdir")
  [[ -n "$pend" ]] || return 0
  first="${pend%% *}"
  for s in $pend; do
    chain="${chain}$(_so_skill_call "$s") -> "
  done
  printf "지금 할 일: %s 호출. 남은 순서: %s%s" "$(_so_skill_call "$first")" "$chain" "$target"
  return 0
}

# 활성 라우팅(oi_required 대 oi_invoked) 단계가 남았는가. rc 0=필요 1=불필요 2=판정 불가.
skill_order_oi_needed() {
  local sdir="$1"
  [[ -n "$sdir" && -d "$sdir" ]] || return 2
  _so_step_pending "$sdir" oi_required oi_invoked
  return $?
}
