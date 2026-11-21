#!/bin/bash
# PostToolUse_Skill_ointaug_format.sh — PostToolUse:Skill hook
# 목적: ointaug 실행 직후 "확장 질의 4항목" 형식 준수를 강제 (F-INTAUG-2)
#
# 배경 (2026-09-13 실사고):
#   F-INTAUG-1 은 "ointaug 를 호출했는가" 만 검사한다.
#   메인이 ointaug 를 호출은 하되 출력에서 `확장 질의:` 블록을 통째로 생략하고
#   의도분석 한 줄만 낸 사례가 발생했다. 사이클이 길어지며 점진적으로 축소됐고,
#   사용자가 "간소화된 게 의도한 바냐"고 묻기 전까지 아무도 감지하지 못했다.
#   SKILL.md 핵심 원칙 1 은 "항상 확장 — 원문보다 짧아지면 절대 안 됨" 인데
#   실제 출력은 원문보다 압축돼 있었다.
#
# 설계 한계 (숨기지 않는다):
#   hook 은 어시스턴트의 ★출력 텍스트에 접근할 수 없다★. PreToolUse/PostToolUse 는
#   도구 입출력만 본다. 따라서 "화면에 4항목을 출력했는가" 를 직접 검사하는 것은 불가능하다.
#   대신 ointaug 가 마커에 ★형식 준수 증거★ 를 남기게 하고 그것을 검사한다.
#   ⇒ 물리 차단 점수 6/10. 마커에만 쓰고 화면에 안 쓰는 우회가 이론상 가능하다.
#     완전 차단이 불가능함을 인정하고, 대신 ★위반을 즉시 가시화★ 하는 데 목적을 둔다.
#
# 동작:
#   Skill('oia') 실행 직후 마커(ointaug_done, 파일명 불변)를 검사한다.
#   - epoch 초만 있는 구 형식  → 경고 출력 (차단하지 않음 — 하위 호환)
#   - 형식 증거가 있는 신 형식 → 4항목 존재 확인, 미달 시 경고
#   경고는 stderr 로 나가 다음 턴 컨텍스트에 실린다.
#
# 왜 block(rc=2) 이 아니라 경고인가:
#   ointaug 는 이미 실행이 끝난 시점이라 차단해도 되돌릴 것이 없다.
#   block 하면 후속 스킬만 막혀 사용자 요청 처리가 중단되는데, 그것은 과잉 조치다.
#   대신 경고를 컨텍스트에 실어 ★같은 턴 안에서 메인이 보강 출력★ 하도록 유도한다.

trap 'exit 0' ERR
INPUT=$(timeout 5 cat 2>/dev/null) || INPUT=""
SKILL_NAME=$(echo "$INPUT" | jq -r '(.tool_input.skill // .tool_input.skill_name // empty)' 2>/dev/null)
SKILL_RAW="$SKILL_NAME"
SKILL_NAME="${SKILL_NAME##*:}"
# [OIA-DUAL] oia 이름 판정 — lib/skill_alias.py(이름 정규화 정본) 경유. rc 0=oia 계열 1=아님 2=거부(foo:oia 등).
#   lib·python 실패(rc>2) 시 현행 case 문 폴백(oia·harness:oia 만 참). 호출자는 이름이 oia 일 때만 부른다.
_oia_name_ok() {
  local _r=1 _l="" _d
  for _d in "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/lib" "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib"; do
    if [[ -f "$_d/skill_alias.py" ]]; then _l="$_d/skill_alias.py"; break; fi
  done
  if [[ -n "$_l" ]] && command -v python3 >/dev/null 2>&1; then
    python3 -I -B "$_l" is_oia "$1" >/dev/null 2>&1 && _r=0 || _r=$?
    if (( _r <= 2 )); then return "$_r"; fi
  fi
  case "$1" in oia|harness:oia) return 0 ;; esac
  return 1
}
# ★[2026-11-13 구 이름 조기 제거] 증표는 Skill('oia') 만 쓴다★
#   구 이름 ointaug, 레거시 oi(TODO-057), oqa 라우터 별칭(args 첫 토큰 route)은 더 이상 증표를 쓰지 않는다.
#   활성 상태 라우팅 증표 oi_invoked 는 아래에서 oia 호출 때 함께 쓴다(파일명 불변 — TODO-059 ① 은 G7·G8 뒤).
case "$SKILL_NAME" in
  oia) _oia_name_ok "$SKILL_RAW" || exit 0 ;;  # 접두사 없음·harness: 만(foo:oia 제외)
  *) exit 0 ;;
esac
# 증표 파일명 — oia 는 구 증표 이름 ointaug_invoked 를 그대로 쓴다(내부 표식 파일명 불변, 구 게이트 호환)
_PRF_NAME="ointaug_invoked"

# ★[2026-10-11] 조용한 실패 금지 — 증표를 못 쓰면 F-INTAUG-3 가 "호출 안 함" 으로 오차단한다. 실패 사유를 stderr 로 남긴다★
if ! source "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/session_id.sh" 2>/dev/null; then
  echo "⚠️ [F-INTAUG-3] ${SKILL_NAME} 호출 증표 기록 실패 — lib/session_id.sh 로드 실패. 다음 도구가 F-INTAUG-3 로 막히면 이 실패가 원인이다." >&2
  exit 0
fi
if ! resolve_uuid "$INPUT"; then
  echo "⚠️ [F-INTAUG-3] ${SKILL_NAME} 호출 증표 기록 실패 — hook 입력에서 session_id 를 얻지 못했다." >&2
  exit 0
fi
[[ -z "$UUID" ]] && exit 0

# 팀/서브에이전트 스킵 — ointaug 는 메인 전용이다
if [[ -n "${PIPELINE_UUID:-}" && "${PIPELINE_UUID:-}" != "$MY_UUID" ]] || [[ "$MY_UUID" != "$UUID" ]]; then
  exit 0
fi
[[ -n "$(printf '%s' "$INPUT" | jq -r '.agent_id // empty' 2>/dev/null)" ]] && exit 0

SESSION_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}"

# ★[2026-10-10 사이클174 F-INTAUG-3] Skill 실제 호출 증표 기록★
#   실사고: 메인이 (당시 이름) ointaug 스킬 호출 없이 session_state 로 ointaug_done 만 직접 써서 게이트를 통과했다(13건 중 9건).
#   마커가 메인이 쓰는 파일이라 "마커 있음" 이 "Skill 호출함" 의 증거가 아니었다.
#   조치: 증표는 이 hook(PostToolUse:Skill — 메인 도구 호출 경로 밖)만 쓴다. 메인의 증표 쓰기·삭제는
#   PreToolUse_ointaug_turn_gate.sh 가 막는다. 판정은 F-INTAUG-1(게이트)·F-INTAUG-3(턴 게이트)·oi_route_guard 가 mtime 으로 한다.
#   state 파일이 있는 메인 세션에만 쓴다(서브에이전트 UUID 에 파일을 만들지 않는다).
if [[ -f "${SESSION_DIR}/state" ]]; then
  _TUID=$(printf '%s' "$INPUT" | jq -r '.tool_use_id // empty' 2>/dev/null)
  # [OIA-DUAL N04·N05·N06·추가09] 증표 대상 input_id 는 PreToolUse(Skill_gate) 결합 oia_bind_<tool_use_id> 에서만 읽는다.
  #   결합이 없으면 legacy=1·input_id 빈값. 모든 증표는 같은 디렉터리 임시 파일 → mv 원자 교체(같은 input_id).
  _B_II=""; _B_GN=""; _B_LG=1; _B_MT=""
  if [[ "$_TUID" =~ ^[A-Za-z0-9_-]{1,128}$ && -f "${SESSION_DIR}/oia_bind_${_TUID}" ]]; then
    _B_II=$(sed -n 's/^input_id=//p' "${SESSION_DIR}/oia_bind_${_TUID}" 2>/dev/null | head -n1) || _B_II=""
    _B_GN=$(sed -n 's/^gen=//p' "${SESSION_DIR}/oia_bind_${_TUID}" 2>/dev/null | head -n1) || _B_GN=""
    _B_LG=$(sed -n 's/^legacy=//p' "${SESSION_DIR}/oia_bind_${_TUID}" 2>/dev/null | head -n1) || _B_LG=1
    [[ "$_B_LG" == "0" ]] || _B_LG=1
    _B_MT=$(stat -c %.9Y "${SESSION_DIR}/oia_bind_${_TUID}" 2>/dev/null) || _B_MT=""
  fi
  _prf_put() {  # $1=증표 이름 $2=내용 → 임시 파일 → mv 원자 교체. 실패 rc 1
    local _t="${SESSION_DIR}/.${1}.tmp.$$"
    if printf '%s\n' "$2" > "$_t" 2>/dev/null && mv -fT "$_t" "${SESSION_DIR}/$1" 2>/dev/null; then return 0; fi
    rm -f "$_t" 2>/dev/null
    return 1
  }
  _PRF_OLD="$(date +%s) $(od -An -N8 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n') ${_TUID} input_id=${_B_II}"
  if ! _prf_put "${_PRF_NAME}" "$_PRF_OLD"; then
    # 메인 세션에서 증표 쓰기 실패 — rc=2 로 stderr 를 메인 컨텍스트에 싣는다(PostToolUse 는 이미 실행된 도구를 되돌리지 않는다)
    echo "⚠️ [F-INTAUG-3] ${SKILL_NAME} 호출 증표 쓰기 실패 — ${SESSION_DIR}/${_PRF_NAME}. 다음 도구가 F-INTAUG-3 로 막히면 이 실패가 원인이다(디스크·권한 확인)." >&2
    exit 2
  fi
  # [OIA-DUAL] 신 증표 oia_invoked — oia 호출만
  if [[ "$SKILL_NAME" == "oia" ]]; then
    _PRF_NEW=$(printf 'input_id=%s\ngen=%s\nlegacy=%s\ntool_use_id=%s\nskill=%s\nbind_mtime=%s\nts=%s' \
      "$_B_II" "$_B_GN" "$_B_LG" "$_TUID" "$SKILL_RAW" "$_B_MT" "$(date +%s)")
    _prf_put oia_invoked "$_PRF_NEW" || echo "⚠️ [F-INTAUG-3] ${SKILL_NAME} 신 증표 oia_invoked 쓰기 실패 — 구 증표(${_PRF_NAME})로 판정된다." >&2
    # [OIA-HYBRID] 전문 적재 표식 oia_full_loaded — 메인 Skill('oia') 가 실제로 실행된 직후에만 쓴다(ADR-079).
    #   내용 skill_sha=<SKILL.md sha256 앞 16자>·ts=<epoch>, 임시 파일 → mv 원자 교체(_prf_put). 팀원·서브에이전트는 위에서 이미 나갔다.
    #   SKILL.md(이 스크립트 위치 기준 ../skills/oia/SKILL.md)를 못 찾으면 쓰지 않는다(표식 없음 = 다음 입력도 전문).
    #   쓰기 실패는 조용히 넘어간다(표식 없음 = 전문, 판정에 불리한 쪽이 아니다).
    _OH_SK=$(realpath -e -- "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/../skills/oia/SKILL.md" 2>/dev/null) || _OH_SK=""
    if [[ -n "$_OH_SK" && -f "$_OH_SK" ]]; then
      _OH_SHA=$(sha256sum "$_OH_SK" 2>/dev/null | cut -c1-16) || _OH_SHA=""
      if [[ "$_OH_SHA" =~ ^[0-9a-f]{16}$ ]]; then
        _prf_put oia_full_loaded "$(printf 'skill_sha=%s\nts=%s' "$_OH_SHA" "$(date +%s)")" || true
      fi
    fi
    # [OIA-DUAL N04] oia 는 파이프라인 활성(PLAN|DEV|TEST|DONE)이면 구 라우터 증표 oi_invoked 도 같은 input_id 로 쓴다(구 oi_route_guard 통과)
    if [[ "$SKILL_NAME" == "oia" ]]; then
      _ST1=""
      read -r _ST1 _ < "${SESSION_DIR}/state" 2>/dev/null || true
      case "$_ST1" in
        PLAN|DEV|TEST|DONE)
          _prf_put oi_invoked "$_PRF_OLD" || echo "⚠️ [F-INTAUG-3] oia 의 oi_invoked 병행 쓰기 실패 — 다음 스킬이 oi_route_guard 에 막히면 이 실패가 원인이다." >&2
          ;;
      esac
    fi
    # [OIA-SHADOW B3-T4] 그림자 기록 — 판정 영향 0, 화면 지시 무변경(stderr 문구·rc 무변경). 실패는 전부 삼킨다.
    #   ① 결합(oia_bind_<tool_use_id>)과 세대 포인터 oia_gen_ptr 대조로 mode 를 정한다(추가08: 입구 판정만 포인터 세대 제한).
    #      current = 결합 input_id·gen 이 포인터와 같음 / stale = 다름(증명 기록 안 함) / legacy = 포인터 없음·깨짐(추가09).
    #   ② oia_route.py(읽기 전용, stdout 만)로 후보 집합을 얻어 oia_proof_<input_id>.json 을 임시 파일 → rename 으로 쓴다(N06·N07).
    #      필드 input_id·gen·legacy·tool_use_id·entry_candidates·state_version·routes_sha·route_ok·ts.
    #   ③ 그림자 로그: 전역 $HOME/.claude/logs/oia_shadow.jsonl(세션 식별 없음) + 자기 세션 logs/oia_shadow_self.jsonl.
    #   ④ 골격 additionalContext: oia_routes.json 의 skeleton 이 true 일 때만 stdout 으로 낸다(끄기 스위치, N24).
    #   oia_duty_*·oia_consumed_* 는 읽지도 쓰지도 않는다(Stop G3 몫, 추가08).
    _OS_LIB=""
    for _d in "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/lib" "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib"; do
      if [[ -f "$_d/oia_route.py" ]]; then _OS_LIB="$_d"; break; fi
    done
    _OS_OUT=$(OS_SD="$SESSION_DIR" OS_LIB="$_OS_LIB" OS_TUID="$_TUID" OS_II="$_B_II" OS_GN="$_B_GN" OS_LG="$_B_LG" \
      OS_SKILL="$SKILL_RAW" OS_GLOBAL="$HOME/.claude/logs/oia_shadow.jsonl" timeout 5 python3 -I -B - 2>/dev/null <<'OIA_SHADOW_PY'
import hashlib, json, os, re, subprocess, sys, time
T0 = time.monotonic()
E = os.environ.get
SD, LIB, TUID = E("OS_SD", ""), E("OS_LIB", ""), E("OS_TUID", "")
II, GN, LG, SKILL, GLOG = E("OS_II", ""), E("OS_GN", ""), E("OS_LG", "1"), E("OS_SKILL", ""), E("OS_GLOBAL", "")
ID_RX, GN_RX = re.compile(r"[0-9]+-[0-9]+"), re.compile(r"[0-9]+")
rec = {"mode": "legacy", "route_ok": False, "proof": False, "skeleton": False, "skeleton_emitted": False, "err": ""}
cands, route_ms, state_line, lane, rsha = [], None, "", "", ""
def kv(p):
    try:
        lines = open(p, encoding="utf-8").read().splitlines()
    except Exception:
        return None
    d = {}
    for ln in lines:
        if "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        if k in d:
            return None
        d[k] = v
    return d
def rd(p):
    try:
        return open(p, "rb").read()
    except Exception:
        return b""
def put(path, text):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        return False
def app(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception:
        pass
try:
    ptr = kv(os.path.join(SD, "oia_gen_ptr"))
    p_ii = (ptr or {}).get("input_id", "")
    p_gn = (ptr or {}).get("gen", "")
    if ptr is not None and ID_RX.fullmatch(p_ii) and GN_RX.fullmatch(p_gn):
        rec["mode"] = "current" if (LG == "0" and II == p_ii and GN == p_gn) else "stale"
    state_raw = rd(os.path.join(SD, "state"))
    state_line = state_raw.decode("utf-8", "replace").split("\n", 1)[0].split(" ", 1)[0]
    sv = hashlib.sha256(state_raw + b"\0" + rd(os.path.join(SD, "classification")) + b"\0" + rd(os.path.join(SD, "status"))).hexdigest()
    routes_p = os.path.join(LIB, "oia_routes.json") if LIB else ""
    routes_b = rd(routes_p) if routes_p else b""
    rsha = hashlib.sha256(routes_b).hexdigest() if routes_b else ""
    try:
        rec["skeleton"] = json.loads(routes_b.decode("utf-8")).get("skeleton") is True
    except Exception:
        rec["skeleton"] = False
    env_p = os.path.join(SD, "ingress", "oia_env_%s.json" % II) if ID_RX.fullmatch(II) else ""
    env = {}
    if env_p and os.path.isfile(env_p):
        try:
            env = json.loads(rd(env_p).decode("utf-8"))
        except Exception:
            env = {}
    if rec["mode"] != "stale" and LIB and env_p:
        if os.path.isfile(env_p):
            # odev-1b 계약 v1: route --env <봉투> → stdout JSON 1줄, rc 0 성공 / 3 실패(route_ok:false). 읽기 전용(I2).
            t1 = time.monotonic()
            try:
                cp = subprocess.run([sys.executable, "-B", os.path.join(LIB, "oia_route.py"), "route", "--env", env_p],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
                out = json.loads(cp.stdout.decode("utf-8").strip().splitlines()[-1])
                if isinstance(out.get("routes_sha"), str) and out.get("routes_sha"):
                    rsha = out["routes_sha"]
                if isinstance(out.get("skeleton"), bool):
                    rec["skeleton"] = out["skeleton"]
                lane = str(out.get("lane") or "")
                if cp.returncode == 0 and out.get("route_ok") is True and isinstance(out.get("candidates"), list):
                    cands = [str(c) for c in out["candidates"]]
                    rec["route_ok"] = True
                else:
                    rec["err"] = "route_rc%d" % cp.returncode
            except subprocess.TimeoutExpired:
                rec["err"] = "route_timeout"
            except Exception as ex:
                rec["err"] = "route_" + type(ex).__name__
            route_ms = round((time.monotonic() - t1) * 1000.0, 3)
        else:
            rec["err"] = "no_env"
    elif rec["mode"] != "stale":
        rec["err"] = "no_route" if not LIB else "no_input_id"
    if rec["mode"] != "stale" and ID_RX.fullmatch(II):
        proof = {"input_id": II, "gen": int(GN) if GN_RX.fullmatch(GN) else None, "legacy": rec["mode"] == "legacy", "tool_use_id": TUID,
                 "entry_candidates": cands, "state_version": sv, "routes_sha": rsha,
                 "route_ok": rec["route_ok"], "ts": int(time.time())}
        rec["proof"] = put(os.path.join(SD, "oia_proof_%s.json" % II), json.dumps(proof, ensure_ascii=False, sort_keys=True) + "\n")
    if rec["skeleton"] and rec["proof"]:
        head = str(env.get("prompt_head", ""))[:200]
        ctx = ("🧭 [oia 골격] 입력번호 %s · 세대 %s · state %s · lane %s · 후보 %s\n"
               "원문 미리보기 = %s\n"
               "이 골격은 참고용이며 판정에 쓰이지 않는다. 확장 블록 9라벨은 응답 텍스트로 직접 쓴다."
               % (II, GN or "-", state_line or "-", lane or "-", ", ".join(cands) or "-", head or "-"))
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}}, ensure_ascii=False) + "\n")
        rec["skeleton_emitted"] = True
except Exception as ex:
    rec["err"] = type(ex).__name__
total_ms = round((time.monotonic() - T0) * 1000.0, 3)
ts = int(time.time())
app(GLOG, {"ts": ts, "mode": rec["mode"], "route_ok": rec["route_ok"], "n_cand": len(cands), "route_ms": route_ms,
           "total_ms": total_ms, "proof": rec["proof"], "skeleton": rec["skeleton"],
           "skeleton_emitted": rec["skeleton_emitted"], "err": rec["err"]})
if SD:
    app(os.path.join(SD, "logs", "oia_shadow_self.jsonl"), dict(rec, ts=ts, input_id=II, gen=GN, tool_use_id=TUID, skill=SKILL,
        candidates=cands, lane=lane, routes_sha=rsha, route_ms=route_ms, total_ms=total_ms, state=state_line))
OIA_SHADOW_PY
) || _OS_OUT=""
    [[ -n "$_OS_OUT" ]] && printf '%s\n' "$_OS_OUT"
  fi
fi
[[ "$SKILL_NAME" == "oia" ]] || exit 0
MARK1="${SESSION_DIR}/ointaug_done"
MARK2="$HOME/.claude/session-env/${UUID}/ointaug_done"

MARK=""
for M in "$MARK1" "$MARK2"; do
  [[ -f "$M" ]] && MARK="$M" && break
done

# 마커 자체가 없으면 F-INTAUG-1 소관이다 — 여기서 중복 경고하지 않는다
[[ -z "$MARK" ]] && exit 0

CONTENT=$(cat "$MARK" 2>/dev/null)

# 4항목 존재 검사 — 마커에 형식 증거가 담긴 경우에만 판정 가능
MISSING=""
echo "$CONTENT" | grep -q '대상:'      || MISSING="${MISSING} 대상"
echo "$CONTENT" | grep -q '조건:'      || MISSING="${MISSING} 조건"
echo "$CONTENT" | grep -q '성공기준:'  || MISSING="${MISSING} 성공기준"
echo "$CONTENT" | grep -q '컨텍스트:'  || MISSING="${MISSING} 컨텍스트"

# 구 형식(epoch 초 단독) — 하위 호환. 전환 안내만 하고 넘어간다
if [[ "$CONTENT" =~ ^[0-9]+$ ]]; then
  cat <<'EOF' >&2
⚠️ [F-INTAUG-2] oia 호출 마커가 구 형식(epoch 초 단독)이다 — 형식 준수를 검증할 수 없다.

oia/SKILL.md 출력 형식은 아래 4항목을 요구한다.
  확장 질의:
  - 대상: {파일/컴포넌트}
  - 조건: {제약}
  - 성공기준: {완료 판정}
  - 컨텍스트: {프로젝트 상태}

다음 호출부터 마커에 형식 증거를 함께 기록하라 (session_state value 에 4항목 포함).
검증 가능한 형태로 남겨야 축소가 재발했을 때 즉시 드러난다.
EOF
  exit 0
fi

if [[ -n "$MISSING" ]]; then
  cat <<EOF >&2
⛔ [F-INTAUG-2] oia 확장 질의 형식 미달 — 누락 항목:${MISSING}

SKILL.md 핵심 원칙 1: "항상 확장 — 원문 질의보다 짧아지면 절대 안 됨".
의도분석 한 줄로 대체하는 축소는 위반이다(2026-09-13 실사고 — 사이클이 길어지며 점진 축소됐다).

지금 이 턴에서 누락 항목을 보강해 출력하라. 4항목 전부 필요하다.
  - 대상: {파일/컴포넌트}   - 조건: {제약}
  - 성공기준: {완료 판정}   - 컨텍스트: {프로젝트 상태}
EOF
  exit 0
fi

exit 0
