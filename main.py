import argparse, csv, random, time, yaml
from contextlib import ExitStack
from pathlib import Path
from browser import open_browser, profile_dir
import common
import platforms
from pacing import Pacing
import human

ROOT = Path(__file__).parent
QUEUE_FIELDS = ["account", "platform", "title", "body_file", "media", "category", "status"]


def resolve_mode(cfg: dict, platform: str, default: str = "draft") -> str:
    """post_mode: 문자열(전체 공통) 또는 {플랫폼: 모드}. 지정이 없으면 default
    (임시저장을 지원하는 플랫폼은 draft, 지원하지 않는 플랫폼은 publish)."""
    pm = cfg.get("post_mode") or default
    mode = (pm.get(platform) if isinstance(pm, dict) else pm) or default
    mode = str(mode).lower()
    if mode not in ("draft", "publish"):
        raise SystemExit(f"post_mode({platform}) 는 draft 또는 publish 여야 합니다: {mode}")
    return mode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="발행 직전까지만")
    ap.add_argument("--force", action="store_true", help="활동시간·일일한도·휴무일·시작지연 무시")
    ap.add_argument("--login-only", metavar="ACCOUNT", help="프로필만 열어 수동 로그인")
    ap.add_argument("--check-login", metavar="ACCOUNT", help="로그인 여부만 확인 (--platform 과 함께). 로그인됨=종료코드 0")
    ap.add_argument("--platform", default="naver", help="--login-only 와 함께 쓸 플랫폼 (naver|instagram|threads)")
    ap.add_argument("--only", metavar="PLATFORM", help="해당 플랫폼의 글만 처리")
    ap.add_argument("--schedule-drafts", metavar="ACCOUNT", help="네이버 임시저장함의 글들을 일괄 예약 발행")
    ap.add_argument("--schedule-at", metavar="DATETIME", help="예약 시각 'YYYY-MM-DD HH:MM' (10분 단위)")
    ap.add_argument("--max-drafts", type=int, default=0, help="--schedule-drafts 최대 처리 건수 (0=전체)")
    ap.add_argument("--private", action="store_true", help="--schedule-drafts 시 공개 설정을 비공개로 선택")
    args = ap.parse_args()

    cfg_path = ROOT / "config.yaml"
    if not cfg_path.exists():
        raise SystemExit("config.yaml 이 없습니다. config.example.yaml 을 복사해 config.yaml 로 만들고 계정을 입력하세요.")
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    accts = {a["name"]: a for a in (cfg.get("accounts") or [])}
    if not accts:
        raise SystemExit("config.yaml 에 accounts 가 비어 있습니다. 계정(name, blog_id)을 입력하세요.")

    def need_account(name):
        if name not in accts:
            raise SystemExit(f"config.yaml 에 없는 계정입니다: {name}  (등록된 계정: {', '.join(accts)})")
        return accts[name]

    def _where(a: dict) -> str:
        if (cfg.get("browser") or "chrome").lower() == "chrome":
            return f"프로필 폴더: {profile_dir(cfg, a)}"
        return f"Dolphin 프로필 ID: {a.get('profile_id', '')}"

    if args.check_login:
        a, plat = need_account(args.check_login), platforms.get(args.platform)
        info = ""
        with open_browser(cfg, a) as page:
            ok = plat.is_logged_in(page)
            if ok and hasattr(plat, "describe_login"):
                try:
                    info = plat.describe_login(page, a)
                except Exception as e:
                    info = f"(추가 정보 확인 실패: {type(e).__name__})"
        print(f"{plat.NAME}: {'LOGGED_IN' if ok else 'NOT_LOGGED_IN'}", flush=True)
        if info:
            print(info, flush=True)
        print(f"(계정 '{a['name']}', {_where(a)})", flush=True)
        raise SystemExit(0 if ok else 3)

    if args.login_only:
        a = need_account(args.login_only)
        plat = platforms.get(args.platform)
        login_cfg = {**cfg, "dolphin": {**(cfg.get("dolphin") or {}), "headless": False}}
        with open_browser(login_cfg, a) as page:
            page.goto(plat.LOGIN_URL)
            print(f"\n[{plat.NAME}] 열린 브라우저에서 계정 '{a['name']}' 로 로그인하세요.", flush=True)
            print(f"(로그인 정보는 이 위치에 저장됩니다: {_where(a)})", flush=True)
            print("('로그인 상태 유지' 체크, 보안 확인이 나오면 끝까지 완료)", flush=True)
            try:
                input("로그인이 끝났으면 이 창에서 Enter 를 누르세요... ")
            except EOFError:
                pass  # GUI 등 입력이 닫힌 환경에서는 바로 마무리
        print("완료. 브라우저를 닫았습니다.", flush=True)
        return

    if args.schedule_drafts:
        import datetime as dt
        if not args.schedule_at:
            raise SystemExit("--schedule-at 'YYYY-MM-DD HH:MM' 을 지정하세요.")
        target_dt = dt.datetime.strptime(args.schedule_at.strip(), "%Y-%m-%d %H:%M")
        a = need_account(args.schedule_drafts)
        naver_mod = platforms.get("naver")
        with open_browser(cfg, a) as page:
            if not naver_mod.is_logged_in(page):
                raise RuntimeError(f"naver 로그아웃 상태입니다 (계정 '{a['name']}', {_where(a)})")
            cnt = naver_mod.schedule_all_drafts(page, a, target_dt, max_count=args.max_drafts,
                                                private=args.private, dry_run=args.dry_run)
        print(f"[종료] 임시저장함 예약 완료: {cnt}건 ({target_dt:%Y-%m-%d %H:%M})", flush=True)
        return

    pace = Pacing(cfg.get("pacing"), ROOT / "state.json")
    common.PACE.update(pace.typing())
    # --dry-run / --force 는 시간대·한도·휴무일·지연을 무시 (테스트용). 입력 속도는 항상 적용.
    free = args.dry_run or args.force
    if not free and not pace.in_active_hours():
        raise SystemExit(f"활동 시간대 밖입니다 (active_hours={pace.c['active_hours']}). 무시하려면 --force")

    qpath = ROOT / "queue.csv"
    reader = csv.DictReader(qpath.open(encoding="utf-8-sig"))
    rows = list(reader)
    fields = list(reader.fieldnames or QUEUE_FIELDS)
    for k in QUEUE_FIELDS:  # 구버전 queue.csv 호환: 없는 열은 추가
        if k not in fields:
            fields.insert(min(len(fields), QUEUE_FIELDS.index(k)), k)
    jittered = free

    def _plat(r):
        return (r.get("platform") or "naver").lower()

    todo = [r for r in rows if r.get("status") == "pending" and (not args.only or _plat(r) == args.only.lower())]
    kind = "dry-run" if args.dry_run else "실제 실행"
    print(f"[시작] {kind} - 대기(pending) {len(todo)}건 / 대기열 전체 {len(rows)}건", flush=True)
    if not todo:
        counts: dict[str, int] = {}
        for r in rows:
            counts[r.get("status") or "(비어 있음)"] = counts.get(r.get("status") or "(비어 있음)", 0) + 1
        print("처리할 글이 없습니다. 대기열 상태: " + (", ".join(f"{k} {v}건" for k, v in counts.items()) or "대기열이 비어 있음"))
        if args.only:
            print(f"(--only {args.only} 필터가 적용되어 있습니다)")
        print("→ 편집 탭에서 '대기열에 등록' 하거나, 대기열 탭에서 행을 선택해 '대기(pending)로 되돌리기'를 누르세요.", flush=True)
        return
    def _save_queue():
        with qpath.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", restval="")
            w.writeheader()
            w.writerows(rows)

    n_done = n_fail = n_skip = 0
    active_account = None
    active_page = None
    active_stack = None
    checked_login: set[tuple[str, str]] = set()

    def _close_browser():
        nonlocal active_account, active_page, active_stack
        if active_stack is not None:
            try:
                active_stack.close()
            finally:
                active_stack = None
                active_page = None
                active_account = None
                checked_login.clear()

    try:
        for idx, row in enumerate(todo, 1):
            row["platform"] = _plat(row)
            plat = platforms.get(row["platform"])
            key = f"{row['account']}:{plat.NAME}"  # 한도·기록은 계정×플랫폼 단위
            if not free:
                ok, why = pace.allow(key)
                if not ok:
                    print(f"[건너뜀] {key} {row['title']}: {why}", flush=True)
                    n_skip += 1
                    continue
                if not jittered:
                    wait = pace.jitter_seconds()
                    print(f"[대기] 시작 지연 {wait / 60:.1f}분")
                    time.sleep(wait)
                    jittered = True
            print(f"[진행 {idx}/{len(todo)}] {key} '{row['title']}'", flush=True)
            browsed = False  # 브라우저를 실제로 열었는지 (열기 전에 실패했으면 글 사이 대기가 필요 없다)
            try:
                # 준비 단계의 오류(없는 계정, 삭제된 글 파일 등)도 이 행의 실패로 처리하고 다음 행으로 넘어간다
                if row["account"] not in accts:
                    raise ValueError(f"config.yaml 에 없는 계정입니다: {row['account']} (등록된 계정: {', '.join(accts)})")
                a = accts[row["account"]]
                mode = resolve_mode(cfg, plat.NAME, "draft" if getattr(plat, "SUPPORTS_DRAFT", False) else "publish")
                body_path = ROOT / row["body_file"]
                if not body_path.is_file():
                    raise FileNotFoundError(f"글 파일이 없습니다: {row['body_file']}")
                body = body_path.read_text(encoding="utf-8-sig")
                hcfg = {"pages": plat.BROWSE_PAGES, **(cfg.get("human") or {})}
                if (cfg.get("human") or {}).get("pages") and plat.NAME != "naver":
                    hcfg["pages"] = plat.BROWSE_PAGES  # config 의 pages 는 네이버용. 다른 플랫폼은 모듈 기본값
                for m in filter(None, (row.get("media") or "").split("|")):  # 미디어 파일이 지워졌는지 미리 확인
                    if not (ROOT / m).exists():
                        raise FileNotFoundError(f"미디어 파일이 없습니다: {m}")
                pre = getattr(plat, "precheck", None)
                if pre:
                    pre(a, row, body, body_path.parent)  # 플랫폼별 사전 검사 (예: 네이버 본문의 사진 파일)
                browsed = True
                if active_account != a["name"] or active_page is None:
                    _close_browser()
                    active_stack = ExitStack()
                    active_page = active_stack.enter_context(open_browser(cfg, a))
                    active_account = a["name"]
                if (a["name"], plat.NAME) not in checked_login:
                    if not plat.is_logged_in(active_page):
                        raise RuntimeError(
                            f"{plat.NAME} 로그아웃 상태입니다 (계정 '{a['name']}', {_where(a)}). "
                            f"login.bat 에서 계정 이름을 '{a['name']}' 로 입력해 {plat.NAME} 에 로그인하세요. "
                            f"로그인 후 'is logged in' 이 확인되어야 합니다. 이 프로그램을 실행한 폴더와 login.bat 을 실행한 폴더가 같은지도 확인하세요")
                    checked_login.add((a["name"], plat.NAME))
                human.browse(active_page, hcfg)  # 게시 전 스크롤/둘러보기
                try:
                    plat.post(active_page, a, row, body, body_path.parent, mode, args.dry_run)
                except Exception:
                    try:
                        active_page.screenshot(path=str(ROOT / "logs" / f"{row['account']}_{plat.NAME}_{int(time.time())}.png"))
                    except Exception:
                        pass
                    _close_browser()  # 오류 시 브라우저 상태를 깨끗이 초기화하고 다음 글에서 다시 연다
                    raise
                if not args.dry_run:
                    human.browse(active_page, hcfg, post=True)  # 게시 후(설정 시)
                row["status"] = "dry" if args.dry_run else ("draft" if mode == "draft" else "done")
                if not args.dry_run:
                    pace.record(key)
                n_done += 1
                print(f"[완료] {key} '{row['title']}' → {row['status']}", flush=True)
            except Exception as e:
                print(f"[실패] {key} {row['title']}: {e}", flush=True)
                row["status"] = "failed"
                n_fail += 1
            _save_queue()
            if idx < len(todo) and browsed:  # 마지막 글 뒤, 또는 브라우저를 열지 않은 실패 뒤에는 쉬지 않는다
                lo, hi = cfg["delay"]["between_posts"]
                wait = random.uniform(lo, hi)
                if wait > 0:
                    print(f"[대기] 다음 글까지 {wait:.0f}초", flush=True)
                    time.sleep(wait)
    finally:
        _close_browser()

    _save_queue()
    print(f"[종료] 성공 {n_done}건 / 실패 {n_fail}건 / 건너뜀 {n_skip}건", flush=True)


if __name__ == "__main__":
    main()
