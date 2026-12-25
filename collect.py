"""GBIS 버스위치정보 수집: 5200/8135/201/9 차량 위치와 잔여석을 data/YYYYMMDD_bus_location.csv에 누적.
환경변수 GBIS_KEY 필요. 잔여석은 5200만 유효(8135=-1, 201·9=0은 미제공으로 추정).

MODE=loop : 한 번 시작해 05:00~09:00 또는 18:00~21:00 동안 5200은 1분, 나머지는 5분 간격 반복
MODE=day  : 09:00~17:55 사이면 1회 수집
MODE=test : 시각과 관계없이 1회 수집 (수동 실행 점검용)
API 하루 한도 1,000회. 평일 예상 호출 약 800회.
공개 저장소용: 차량번호는 코드(V+8자리)로 바꿔 저장하고, 오류는 종류만 기록한다."""
import os, csv, json, time, hmac, hashlib, subprocess, urllib.request, urllib.parse, datetime as dt

KEY = os.environ.get("GBIS_KEY", "").strip()
MODE = os.environ.get("MODE", "test")
ROUTES = {"5200": "200000299", "8135": "241007270", "201": "223000132", "9": "223000105"}
KST = dt.timezone(dt.timedelta(hours=9))
END = dt.datetime(2027, 1, 15, 22, 0, tzinfo=KST)
HOLIDAYS = {dt.date(2026, 12, 25), dt.date(2027, 1, 1)}
COLS = ["수집시각", "노선", "차량번호", "정류장순번", "정류장ID", "잔여석", "혼잡도", "오류", "상태"]
PUSH_EVERY = 10  # 분

def now():
    return dt.datetime.now(KST)

def mask(plate):
    """같은 차량은 같은 코드가 된다. 비밀값(API 키)을 모르면 차량번호로 되돌리기 어렵다."""
    if not plate:
        return ""
    return "V" + hmac.new(KEY.encode(), str(plate).encode(), hashlib.sha256).hexdigest()[:8]

def fetch(rid):
    q = urllib.parse.urlencode({"serviceKey": KEY, "routeId": rid, "format": "json"})
    url = "https://apis.data.go.kr/6410000/buslocationservice/v2/getBusLocationListv2?" + q
    d = json.loads(urllib.request.urlopen(url, timeout=20).read())
    items = d["response"].get("msgBody", {}).get("busLocationList", []) or []
    return [items] if isinstance(items, dict) else items

def collect(names):
    t = now()
    stamp = t.strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for name in names:
        try:
            items = fetch(ROUTES[name])
            for it in items:
                rows.append([stamp, name, mask(it.get("plateNo")), it.get("stationSeq"), it.get("stationId"),
                             it.get("remainSeatCnt"), it.get("crowded"), "", it.get("stateCd")])
            if not items:
                rows.append([stamp, name, "", "", "", "", "", "운행차량없음", ""])
        except Exception as e:
            err = f"{type(e).__name__} {getattr(e, 'code', '')}".strip()
            rows.append([stamp, name, "", "", "", "", "", err, ""])
    os.makedirs("data", exist_ok=True)
    path = f"data/{t:%Y%m%d}_bus_location.csv"
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(COLS)
        w.writerows(rows)
    print(f"{stamp} {path} {len(rows)} rows", flush=True)

def git(*args):
    return subprocess.run(["git", *args]).returncode == 0

def pull():
    if git("pull", "--rebase"):
        return True
    git("rebase", "--abort")
    return False

def push():
    """data 폴더를 커밋하고 올린다. GitHub Actions 밖에서는 아무것도 하지 않는다."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or not os.path.isdir("data"):
        return True
    git("add", "data")
    git("commit", "-q", "-m", f"collect {now():%F %H:%M}")  # 변경이 없으면 실패해도 무방
    for _ in range(3):
        if pull() and git("push", "-q"):
            return True
        time.sleep(5)
    print("push 실패: 다음 주기에 다시 시도", flush=True)
    return False

def loop_window(t):
    """지금 시작한 반복 작업이 맡을 (시작, 끝). 해당 없으면 None."""
    at = lambda h: t.replace(hour=h, minute=0, second=0, microsecond=0)
    if 3 <= t.hour < 9:
        return at(5), at(9)
    if 16 <= t.hour < 21:
        return at(18), at(21)
    return None

def main():
    if not KEY:
        raise SystemExit("GBIS_KEY 비어 있음: GitHub Secrets 확인")
    t = now()
    if t > END:
        print("수집 종료 시각 경과: 호출하지 않음")
        return
    if MODE == "test":
        collect(list(ROUTES))
        if not push():
            raise SystemExit("push 실패")
        return
    if t.weekday() >= 5 or t.date() in HOLIDAYS:
        print("주말·공휴일: 수집하지 않음")
        return
    if MODE == "day":
        if dt.time(9, 0) <= t.time() < dt.time(17, 55):
            collect(list(ROUTES))
            if not push():
                raise SystemExit("push 실패")
        return
    window = loop_window(t)
    if not window:
        print("반복 수집 시간대가 아님")
        return
    start, end = window
    while now() < start:
        time.sleep(min(60, max(1, (start - now()).total_seconds())))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pull()  # 대기하는 동안 올라온 자료를 먼저 받는다
    last_others = last_push = None
    while now() < end:
        t = now()
        names = ["5200"]
        if last_others is None or t.minute // 5 != last_others:
            names = list(ROUTES)
            last_others = t.minute // 5
        collect(names)
        if last_push is None or (t - last_push).total_seconds() >= PUSH_EVERY * 60:
            push()
            last_push = t
        time.sleep(60 - now().second % 60)  # 다음 분 정각
    if not push():
        raise SystemExit("마지막 push 실패")

if __name__ == "__main__":
    main()
