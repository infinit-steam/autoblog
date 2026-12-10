"""Dolphin{Anty} Local API 래퍼 + Playwright CDP 연결."""
from contextlib import contextmanager
from urllib.parse import urlparse, urlunparse
import requests
from playwright.sync_api import sync_playwright


class Dolphin:
    def __init__(self, base: str, token: str):
        self.base = base.strip().rstrip("/")
        self.token = token.strip()
        if not self.base:
            raise ValueError("dolphin.local_api 주소가 비어 있습니다.")
        if not self.token:
            raise ValueError("dolphin.token (또는 환경변수 DOLPHIN_API_TOKEN)이 비어 있습니다.")
        self.host = urlparse(self.base).hostname or "127.0.0.1"
        self.authenticate()

    def authenticate(self):
        try:
            r = requests.post(
                f"{self.base}/v1.0/auth/login-with-token",
                json={"token": self.token},
                timeout=15,
            )
            r.raise_for_status()
        except requests.RequestException as e:
            raise RuntimeError(
                f"Dolphin{{Anty}} Local API 인증/연결 실패 ({self.base}): {e}\n"
                "Dolphin 앱이 실행 중인지, local_api 포트와 API 토큰이 올바른지 확인하세요."
            ) from e
        try:
            data = r.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("success") is False:
            raise RuntimeError(f"Dolphin API 토큰 인증 실패: {data}")

    def start(self, profile_id: str, headless: bool = False) -> dict:
        pid = str(profile_id).strip()
        params = {"automation": 1}
        if headless:
            params["headless"] = 1
        try:
            r = requests.get(
                f"{self.base}/v1.0/browser_profiles/{pid}/start",
                params=params,
                timeout=60,
            )
            if not r.ok:
                detail = r.text.strip()
                if r.status_code == 409:
                    raise RuntimeError(
                        f"Dolphin 프로필({pid}) 시작 충돌(409): 프로필이 이미 열려 있거나 사용 중입니다.\n"
                        f"Dolphin 앱에서 해당 프로필을 닫은(Stop) 뒤 다시 실행하세요. (응답: {detail})"
                    )
                raise RuntimeError(f"Dolphin 프로필({pid}) 시작 실패 (HTTP {r.status_code}): {detail}")
        except RuntimeError:
            raise
        except requests.RequestException as e:
            raise RuntimeError(
                f"Dolphin 프로필({pid}) 시작 요청 실패: {e}\n"
                "Dolphin 앱 실행 여부, 프로필 ID, 유료 플랜(automation 지원)을 확인하세요."
            ) from e
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(
                f"프로필 시작 실패({pid}): {data} "
                "(유료 automation 플랜 여부, 프로필이 이미 열려 있는지, 프로필 ID를 확인하세요)"
            )
        auto = data.get("automation") or {}
        if not auto.get("wsEndpoint"):
            raise RuntimeError(f"프로필({pid}) 응답에 automation.wsEndpoint 가 없습니다: {data}")
        return auto  # {"port":..., "wsEndpoint":...}

    def ws_url(self, auto: dict) -> str:
        """automation 응답(port, wsEndpoint)을 Playwright connect_over_cdp 용 WebSocket URL로 변환."""
        ep = str(auto["wsEndpoint"]).strip()
        if ep.startswith(("ws://", "wss://")):
            u = urlparse(ep)
            if self.host not in ("127.0.0.1", "localhost") and u.hostname in ("127.0.0.1", "localhost") and u.port:
                return urlunparse(u._replace(netloc=f"{self.host}:{u.port}"))
            return ep
        port = auto.get("port")
        if not port:
            raise RuntimeError(f"automation 응답에 port 가 없습니다: {auto}")
        if not ep.startswith("/"):
            ep = f"/{ep}"
        return f"ws://{self.host}:{port}{ep}"

    def stop(self, profile_id: str):
        pid = str(profile_id).strip()
        requests.get(f"{self.base}/v1.0/browser_profiles/{pid}/stop", timeout=30)


@contextmanager
def open_profile(dolphin: Dolphin, profile_id: str, headless: bool = False):
    auto = dolphin.start(profile_id, headless=headless)
    ws = dolphin.ws_url(auto)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(ws)
        try:
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if not headless:
                try:
                    page.bring_to_front()
                except Exception:
                    pass
            yield page
        finally:
            try:
                browser.close()
            except Exception:
                pass
            try:
                dolphin.stop(profile_id)
            except Exception as e:
                print(f"[주의] Dolphin 프로필({profile_id}) 종료 실패: {e}", flush=True)
