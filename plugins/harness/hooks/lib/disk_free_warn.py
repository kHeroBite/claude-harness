# 점검 경로의 디스크 여유 공간이 기준(GB) 미만이면 한국어 경고 1줄을 출력하는 판정 모듈
# 경고 전용: 모든 예외를 삼키고 항상 rc=0 으로 끝난다(fail-open, 차단 없음).
# 사용법: python3 -I -B disk_free_warn.py [점검경로 ...]   (기준은 환경변수 DISK_FREE_WARN_GB, 기본 20)
import os
import shutil
import sys

기본_기준_GB = 20.0


def 기준값_읽기():
    """환경변수 DISK_FREE_WARN_GB 를 읽는다. 숫자가 아니거나 음수·비유한이면 기본값을 쓴다."""
    원문 = os.environ.get("DISK_FREE_WARN_GB", "")
    try:
        값 = float(원문)
    except (TypeError, ValueError):
        return 기본_기준_GB
    if 값 != 값 or 값 in (float("inf"), float("-inf")) or 값 < 0:
        return 기본_기준_GB
    return 값


def 점검경로_정하기(인자):
    """인자가 없으면 홈과 /mnt/c 중 존재하는 경로를 쓴다."""
    if 인자:
        return list(인자)
    후보 = [os.path.expanduser("~"), "/mnt/c"]
    return [경로 for 경로 in 후보 if 경로 and os.path.isdir(경로)]


def 여유_GB(경로):
    """경로의 여유 공간(GB). 읽을 수 없으면 None."""
    try:
        return shutil.disk_usage(경로).free / (1024 ** 3)
    except Exception:
        return None


def 경고_만들기(경로들, 기준):
    """기준 미만인 경로마다 경고 한 줄을 만든다. 이상이면 빈 목록."""
    줄들 = []
    중복 = set()
    for 경로 in 경로들:
        여유 = 여유_GB(경로)
        if 여유 is None:
            continue
        # 같은 디스크(같은 여유 값)는 한 번만 알린다
        키 = round(여유, 3)
        if 키 in 중복:
            continue
        if 여유 < 기준:
            중복.add(키)
            줄들.append(
                "⚠️ [디스크 여유 부족] %s 여유 %.1fGB < 기준 %gGB — 대용량 수집·빌드 전에 공간을 확보하세요(경고만, 차단 없음)."
                % (경로, 여유, 기준)
            )
    return 줄들


def main():
    try:
        기준 = 기준값_읽기()
        for 줄 in 경고_만들기(점검경로_정하기(sys.argv[1:]), 기준):
            print(줄)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
