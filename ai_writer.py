"""AI 글 생성 (OpenAI / Claude API). GUI/CLI 공용, 화면 없음.

주제·프롬프트·말투·분량·키워드(+선택적으로 사진)를 보내 제목 / 네이버 본문 / 인스타 캡션을 JSON 으로 받는다.
설정: config.yaml 의 `ai:` 섹션 (api_key 또는 환경변수 OPENAI_API_KEY / ANTHROPIC_API_KEY).
"""
import base64
import io
import json
import os
import re
from pathlib import Path

import requests
import yaml

import topics
from common import IMAGE_EXT, VIDEO_EXT, normalize_image_markers

ROOT = Path(__file__).resolve().parent
TONES_PATH = ROOT / "tone_presets.json"
DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # 정책 거절 시 서버가 자동으로 다른 모델로 재시도
IG_CAPTION_MAX, IG_HASHTAG_MAX = 2200, 30
THREADS_MAX, THREADS_HASHTAG_MAX = 500, 1  # 스레드: 글자 수 제한, 주제 태그는 게시물당 1개로 알려져 있음
MARKER_RE = re.compile(r"^\s*\[\[image:(.+?)\]\]\s*$", re.M)

DEFAULT_TONES = [
    {"name": "친근한 후기체", "instruction": "직접 써 본 사람이 이웃에게 이야기하듯 편하고 따뜻한 말투(~했어요, ~더라고요). 과장 없이 솔직하게, 장단점을 함께."},
    {"name": "정보 전달체", "instruction": "독자가 궁금해하는 정보를 소제목과 짧은 문단으로 정리. 단정적이고 간결한 존댓말(~합니다). 감탄사·이모지 최소."},
    {"name": "전문가 설명체", "instruction": "해당 분야를 잘 아는 사람이 차분히 설명하는 말투. 근거와 이유를 들되 어려운 용어는 풀어서."},
    {"name": "감성 에세이체", "instruction": "장면과 감정을 묘사하는 담백한 문장. 짧은 문단, 여운 있는 마무리."},
    {"name": "간결한 홍보체", "instruction": "핵심 혜택을 먼저, 짧고 힘 있는 문장. 과장·허위·최상급 남발 금지."},
]

SYSTEM = """당신은 한국어 블로그(네이버)와 인스타그램 콘텐츠를 쓰는 카피라이터입니다.

가장 중요한 규칙 - 사실 원칙:
1. 글에 쓰는 모든 구체적 서술은 (a) 사용자의 요청·주제 메모에 있거나 (b) 첨부 사진에서 직접 보이는 것이어야 합니다. 입력에 없는 것은 쓰지 않고 '생략'합니다. 모르는 것을 '일반적인 표현'으로 얼버무려 쓰는 것도 금지입니다.
2. 입력에 없으면 쓰지 말아야 할 것의 예: 맛·식감·향·온도, 가격·할인, 주차·위치·영업시간, 방문 요일·시간대·날씨·동행, 혼잡도·대기·예약 여부, 직원·서비스 평가, 제품의 재질·무게·크기·성능·수치, 장단점, 효능.
   "주말엔 붐벼요", "예약하고 가세요", "가볍고 휴대하기 좋아요", "촉촉하고 달지 않아요"처럼 일반론처럼 들려도 입력에 없으면 사실 주장이므로 쓰지 않습니다.
3. 1인칭 경험("먹어 봤어요", "앉았어요")은 사용자가 말한 경험만 씁니다. 감상과 분위기도 입력에서 나온 것만 씁니다.
4. 정보가 부족하면 분량을 채우려 하지 마세요. 분량은 '최대'입니다. 지어내서 늘린 긴 글보다 사실만 담은 짧은 글이 낫습니다. 짧게 쓴 경우 notes 에 어떤 정보를 더 주면 풍부해지는지 적습니다.
5. 위 원칙을 지키지 못하고 입력에 없는 구체적 서술을 썼다면, 그 문장을 unverified 배열에 그대로 모두 적습니다. 모두 지켰다면 빈 배열입니다.

그 밖의 규칙:
- 의학적 효능, 수익 보장, 최고/1위 같은 검증 불가한 주장은 쓰지 않습니다.
- 사진 속 사람의 신원을 추측하지 않습니다. 사진에 보이는 내용만 묘사합니다.
- 글은 직접 쓴 것처럼 자연스럽게, 같은 문장 구조를 반복하지 않습니다. 상투적인 AI 문투(예: "~에 대해 알아보겠습니다", "결론적으로")는 피합니다.
- title 은 네이버 글 제목입니다 (40자 안팎, 클릭을 유도하되 과장 금지).
- naver_body: 본문만 씁니다 (제목 제외). 문단은 빈 줄로 구분하고 마크다운 문법은 쓰지 않습니다. 첨부 사진이 있으면 내용에 맞는 문단과 문단 사이에 [[image:../media/파일명]] 만 있는 별도의 줄을 넣습니다. 문장 중간이나 문장 앞뒤에 붙여 쓰면 안 됩니다. 파일명은 아래 '사용 가능한 파일'에 있는 것만, 한 번씩만 씁니다.
- instagram_caption: 첫 줄에 시선을 끄는 문장, 이어서 본문, 마지막에 관련 해시태그(최대 10개). 이미지 마커는 넣지 않습니다.
- threads_post: 스레드에 올릴 글입니다. 반드시 500자 이하(해시태그 포함). 인스타 캡션을 줄인 것이 아니라 스레드에 맞는 대화체 글로 새로 씁니다. 첫 문장으로 시선을 끌고 짧은 문단으로 나눕니다. 해시태그는 많아야 1개(없어도 됨)이고 이모지는 최소화합니다. 이미지 마커는 넣지 않습니다.
- 요청되지 않은 플랫폼의 필드는 빈 문자열로 둡니다.
- notes: 사용자에게 알릴 짧은 메모(예: 사진이 흐려 제외한 것, 확인이 필요한 사실). 없으면 빈 문자열."""

SYSTEM_STRICT = SYSTEM
_TAIL = SYSTEM[SYSTEM.index("그 밖의 규칙:"):]
SYSTEM_PREDICT = """당신은 한국어 블로그(네이버)와 인스타그램 콘텐츠를 쓰는 카피라이터입니다.

작성 방식 - 추정 허용(분량 맞춤):
1. 사용자가 준 정보를 뼈대로 삼아, 그 주제의 글에 자연스럽게 들어갈 만한 내용을 상상해서 보충합니다. 예: 분위기와 감각적 묘사, 그 정보가 독자에게 주는 의미, 이용 팁, 장점과 아쉬운 점, 어울리는 사람이나 상황, 소감, 마무리 권유. 정보가 적어도 요청한 분량을 채웁니다.
2. 분량은 목표치입니다. 네이버 본문은 요청한 글자 수의 90~110%로 씁니다. 지나치게 짧게 쓰지 마세요. 문단 수와 소제목 없이 자연스러운 흐름으로 늘립니다.
3. 보충한 내용은 사용자가 말한 사실과 모순되면 안 되고, 사용자가 겪은 일처럼 쓰는 1인칭 경험도 입력과 어긋나지 않는 선에서만 씁니다.
4. 입력에 없으면 절대 쓰지 않는 것: 구체적 숫자(가격·할인율·시간·거리·용량·인원·평점), 상호·주소·전화번호·URL, 날짜·요일, 효능·의학·안전에 관한 주장, 최고·1위·유일 같은 최상급 주장, 다른 업체와의 비교나 비방.
5. 입력에 없는 내용을 추정해서 쓴 문장은 빠짐없이 unverified 배열에 문장 그대로 적습니다 (사용자가 실제와 맞는지 확인합니다). 입력을 그대로 옮긴 문장은 적지 않습니다.

""" + _TAIL

MODES = {
    "predict": {"label": "추정 허용 (분량 맞춤)", "system": SYSTEM_PREDICT},
    "strict": {"label": "사실만 (엄격)", "system": SYSTEM_STRICT},
}
DEFAULT_MODE = "predict"

SYSTEM_CUSTOM_SUFFIX = """
출력 형식 규칙 (반드시 준수):
- 지정된 JSON 스키마로만 응답하세요.
- title: 네이버 블로그 글 제목
- naver_body: 본문만 작성 (제목 제외). 문단은 빈 줄로 구분하고 마크다운 문법은 쓰지 마세요. 사용 가능한 이미지가 있으면 문맥에 맞는 문단 사이 별도 줄에 [[image:../media/파일명]] 만 넣으세요.
- instagram_caption, threads_post: 요청되지 않은 플랫폼은 빈 문자열("")로 두세요.
- notes: 특이사항이 없으면 빈 문자열(""), unverified: 없으면 빈 배열([])로 두세요."""

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "naver_body": {"type": "string"},
        "instagram_caption": {"type": "string"},
        "threads_post": {"type": "string"},
        "notes": {"type": "string"},
        "unverified": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "naver_body", "instagram_caption", "threads_post", "notes", "unverified"],
    "additionalProperties": False,
}


class AIError(Exception):
    """사용자에게 그대로 보여줄 수 있는 한국어 오류."""


# ---------------------------------------------------------------- 설정 / 프리셋
def detect_provider(model: str, api_key: str, explicit: str = "") -> str:
    p = (explicit or "").strip().lower()
    if p in ("openai", "anthropic"):
        return p
    m = (model or "").strip().lower()
    if m.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-")):
        return "openai"
    if m.startswith("claude-"):
        return "anthropic"
    k = (api_key or "").strip()
    if k.startswith("sk-ant-"):
        return "anthropic"
    if k.startswith("sk-"):
        return "openai"
    return "anthropic"


def load_ai_config() -> dict:
    try:
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    except OSError:
        cfg = {}
    ai = cfg.get("ai") or {}
    model = ai.get("model") or DEFAULT_MODEL
    api_key = (
        ai.get("api_key")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or ""
    ).strip()
    provider = detect_provider(model, api_key, ai.get("provider", ""))
    return {
        "provider": provider,
        "api_key": api_key,
        "model": model,
        "effort": ai.get("effort") or "medium",
        "max_images": int(ai.get("max_images") or 6),
        # Haiku 5.5 는 서버 측 거절 폴백을 지원하지 않는다 → 자동으로 끈다
        "use_fallback": bool(ai.get("use_fallback", True)) and "haiku" not in str(model).lower(),
    }


def load_tones() -> list[dict]:
    try:
        data = json.loads(TONES_PATH.read_text(encoding="utf-8"))
        tones = [t for t in data if t.get("name") and t.get("instruction")]
        if tones:
            return tones
    except (OSError, ValueError):
        pass
    return [dict(t) for t in DEFAULT_TONES]


def save_tones(tones: list[dict]):
    TONES_PATH.write_text(json.dumps(tones, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 요청 만들기
def encode_image(path: Path, max_side: int = 1280) -> tuple[str, str]:
    """긴 변 max_side 로 줄여 JPEG base64 로. 전송량과 비용을 줄인다."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(path))
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=85)
    return "image/jpeg", base64.standard_b64encode(buf.getvalue()).decode("ascii")


def build_content(topic: str, prompt: str, tone: dict | None, platforms, naver_chars: int, ig_chars: int,
                  keywords: str, use_images: bool, max_images: int, mode: str = DEFAULT_MODE,
                  threads_chars: int = 300) -> tuple[list[dict], list[str], list[str]]:
    """user 메시지 content 블록, 사진으로 보낸 파일명, 알림 메모를 돌려준다."""
    files = topics.media_files(topic)
    imgs = [f for f in files if f.suffix.lower() in IMAGE_EXT]
    vids = [f for f in files if f.suffix.lower() in VIDEO_EXT]
    sent = imgs[:max_images] if use_images else []
    notes = []
    if use_images and len(imgs) > max_images:
        notes.append(f"이미지 {len(imgs)}장 중 앞의 {max_images}장만 AI에게 보냈습니다 (설정 ai.max_images)")
    plat_names = [topics.PLATFORMS[p]["label"] for p in platforms]
    memo = topics.read_memo(topic).strip()

    lines = [f"# 요청\n{prompt.strip()}", "",
             "# 조건",
             f"- 작성할 플랫폼: {', '.join(plat_names)}"]
    if tone:
        lines.append(f"- 말투({tone['name']}): {tone['instruction']}")
    if "naver" in platforms:
        lines.append(
            f"- 네이버 본문 분량: 공백 포함 {int(naver_chars * 0.9)}~{int(naver_chars * 1.1)}자 (목표 {naver_chars}자)"
            if mode == "predict" else
            f"- 네이버 본문 분량: 공백 포함 최대 약 {naver_chars}자 (정보가 부족하면 이보다 짧아도 됨. 지어내서 채우지 말 것)")
    if "instagram" in platforms:
        lines.append(
            f"- 인스타 캡션 분량: 해시태그 제외 약 {ig_chars}자 (±20%)" if mode == "predict" else
            f"- 인스타 캡션 분량: 해시태그 제외 최대 약 {ig_chars}자 (정보가 부족하면 더 짧아도 됨)")
    if "threads" in platforms:
        cap = min(threads_chars, THREADS_MAX)
        lines.append(
            f"- 스레드 글 분량: 해시태그 포함 약 {cap}자 (±20%, 반드시 {THREADS_MAX}자 이하)" if mode == "predict" else
            f"- 스레드 글 분량: 해시태그 포함 최대 약 {cap}자 (정보가 부족하면 더 짧아도 됨, 반드시 {THREADS_MAX}자 이하)")
    if keywords.strip():
        lines.append(f"- 자연스럽게 넣을 키워드: {keywords.strip()}")
    if memo:
        lines += ["", f"# 주제 메모\n{memo}"]
    lines += ["", "# 사용 가능한 파일 (media/)"]
    if sent:
        lines.append("이미지(아래에 첨부): " + ", ".join(f.name for f in sent))
    elif imgs:
        lines.append("이미지(내용은 보지 못함, 마커로 배치하지 말 것): " + ", ".join(f.name for f in imgs))
    else:
        lines.append("이미지 없음")
    if vids:
        lines.append("영상(내용 미확인): " + ", ".join(f.name for f in vids))

    content: list[dict] = [{"type": "text", "text": "\n".join(lines)}]
    for f in sent:
        media_type, data = encode_image(f)
        content.append({"type": "text", "text": f"[이미지 파일명: {f.name}]"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}})
    return content, [f.name for f in sent], notes


# ---------------------------------------------------------------- 결과 검증/보정
def normalize_result(result: dict, platforms, image_names: list[str],
                     mode: str = DEFAULT_MODE) -> tuple[dict, list[str], list[str]]:
    """결과를 보정하고 (결과, 재생성이 필요한 문제들, 사용자 알림)을 돌려준다."""
    r = {k: (result.get(k) or "").strip() for k in ("title", "naver_body", "instagram_caption", "threads_post", "notes")}
    r["unverified"] = [s.strip() for s in (result.get("unverified") or []) if str(s).strip()]
    label = ("AI가 추정해 쓴 문장 — 실제와 맞는지 확인하세요" if mode == "predict"
             else "입력에 없던 서술(AI 자체 신고) — 사실인지 확인하세요")
    problems, warns = [], [f"{label}: {s}" for s in r["unverified"]]
    if "naver" not in platforms:
        r["naver_body"] = ""
    if "instagram" not in platforms:
        r["instagram_caption"] = ""
    if "threads" not in platforms:
        r["threads_post"] = ""

    if r["naver_body"]:
        known = set(image_names)

        def fix(m):
            name = Path(m.group(1).strip().replace("\\", "/")).name
            if name in known:
                return f"[[image:../media/{name}]]"
            warns.append(f"본문에 없는 이미지 마커를 제거했습니다: {m.group(1).strip()}")
            return ""
        r["naver_body"] = normalize_image_markers(r["naver_body"])  # 문장 중간의 마커는 문단 아래 한 줄로
        r["naver_body"] = re.sub(r"\n{3,}", "\n\n", MARKER_RE.sub(fix, r["naver_body"])).strip()
        if not r["title"]:
            problems.append("title 이 비어 있습니다")
    if "naver" in platforms and not r["naver_body"]:
        problems.append("naver_body 가 비어 있습니다")

    if "instagram" in platforms:
        cap = r["instagram_caption"]
        if not cap:
            problems.append("instagram_caption 이 비어 있습니다")
        if len(cap) > IG_CAPTION_MAX:
            problems.append(f"instagram_caption 이 {len(cap)}자로 {IG_CAPTION_MAX}자를 넘습니다")
        tags = len(re.findall(r"#\w+", cap))
        if tags > IG_HASHTAG_MAX:
            problems.append(f"해시태그가 {tags}개로 {IG_HASHTAG_MAX}개를 넘습니다")

    if "threads" in platforms:
        th = r["threads_post"]
        th = re.sub(r"\[\[image:.*?\]\]", "", th).strip()  # 스레드 글에는 이미지 마커가 필요 없다
        r["threads_post"] = th
        if not th:
            problems.append("threads_post 가 비어 있습니다")
        if len(th) > THREADS_MAX:
            problems.append(f"threads_post 가 {len(th)}자로 {THREADS_MAX}자를 넘습니다. {THREADS_MAX}자 이하로 줄이세요")
        tags = len(re.findall(r"#\w+", th))
        if tags > THREADS_HASHTAG_MAX:
            problems.append(f"threads_post 의 해시태그가 {tags}개입니다. {THREADS_HASHTAG_MAX}개 이하로 줄이세요")
    return r, problems, warns


def inject_images_evenly(body: str, image_names: list[str], links: list[str] | None = None) -> str:
    """본문 맨 앞에 [[image:../media/파일명]] (또는 @@링크) 마커를 순서대로 모두 배치하고 아래에 본문을 둔다."""
    if not image_names or not body.strip() or MARKER_RE.search(body):
        return body
    clean_links = [l.strip() for l in (links or [])]

    def _marker(idx: int) -> str:
        name = image_names[idx]
        link = ""
        if len(clean_links) == 1:
            link = clean_links[0]
        elif idx < len(clean_links):
            link = clean_links[idx]
        return f"[[image:../media/{name}@@{link}]]" if link else f"[[image:../media/{name}]]"

    markers = "\n".join(_marker(i) for i in range(len(image_names)))
    return f"{markers}\n\n{body.strip()}"


# ---------------------------------------------------------------- 호출
def make_client(ai_cfg: dict):
    if not ai_cfg["api_key"]:
        raise AIError("API 키가 없습니다. config.yaml 의 ai.api_key 에 넣거나 환경변수 OPENAI_API_KEY / ANTHROPIC_API_KEY 를 설정하세요.")
    if ai_cfg.get("provider") == "openai":
        return None
    import anthropic
    return anthropic.Anthropic(api_key=ai_cfg["api_key"], timeout=240.0)


def _to_openai_messages(messages: list[dict], system: str) -> list[dict]:
    out = [{"role": "system", "content": system}]
    for msg in messages:
        c = msg["content"]
        if isinstance(c, list):
            parts = []
            for b in c:
                if b.get("type") == "text":
                    parts.append({"type": "text", "text": b["text"]})
                elif b.get("type") == "image":
                    src = b["source"]
                    parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"},
                    })
            out.append({"role": msg["role"], "content": parts})
        else:
            out.append({"role": msg["role"], "content": c})
    return out


def _call_openai(ai_cfg: dict, messages: list[dict], system: str) -> tuple[str, dict, str]:
    model = ai_cfg["model"]
    if str(model).lower().startswith("claude-"):
        raise AIError(f"OpenAI API 키가 설정되었지만 model 이 '{model}' 입니다. config.yaml 의 ai.model 을 gpt-4.1 또는 gpt-4.1-mini 등으로 바꾸세요.")
    is_reasoning = bool(re.match(r"^(o1|o3|o4|gpt-5)", str(model).lower()))
    payload = {
        "model": model,
        "messages": _to_openai_messages(messages, system),
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "autoblog_post", "strict": True, "schema": SCHEMA},
        },
    }
    if is_reasoning:
        payload["max_completion_tokens"] = 16000
        payload["reasoning_effort"] = ai_cfg["effort"]
    else:
        payload["max_tokens"] = 16000
        payload["temperature"] = 0.7

    try:
        r = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {ai_cfg['api_key']}", "Content-Type": "application/json"},
            json=payload,
            timeout=120,
        )
    except requests.RequestException as e:
        raise AIError(f"OpenAI 네트워크 오류: {e}") from e

    if not r.ok:
        try:
            err_msg = r.json().get("error", {}).get("message") or r.text
        except ValueError:
            err_msg = r.text
        if r.status_code == 401:
            raise AIError("OpenAI API 키가 올바르지 않습니다. config.yaml 의 ai.api_key 를 확인하세요.")
        if r.status_code == 403:
            raise AIError(f"이 OpenAI API 키로는 해당 모델/기능을 쓸 수 없습니다: {err_msg}")
        if r.status_code == 429:
            raise AIError(f"OpenAI 요청 한도(또는 크레딧 부족)입니다: {err_msg}")
        raise AIError(f"OpenAI API 오류({r.status_code}): {err_msg}")

    body = r.json()
    choice = (body.get("choices") or [{}])[0]
    finish = choice.get("finish_reason")
    if finish == "content_filter":
        raise AIError("OpenAI 콘텐츠 정책에 의해 작성이 차단되었습니다. 주제나 표현을 바꿔 보세요.")
    if finish == "length":
        raise AIError("응답이 길이 제한에서 잘렸습니다. 분량을 줄여 다시 시도하세요.")
    msg = choice.get("message") or {}
    if msg.get("refusal"):
        raise AIError(f"AI가 작성을 거절했습니다: {msg['refusal']}")
    text = msg.get("content") or ""
    u = body.get("usage") or {}
    usage = {"input": int(u.get("prompt_tokens") or 0), "output": int(u.get("completion_tokens") or 0)}
    return text, usage, str(body.get("model") or model)


def generate_text(prompt: str, ai_cfg: dict | None = None) -> str:
    """일반 텍스트 응답 생성 (제목 뒷말 목록 등 비JSON 출력용)."""
    if not prompt.strip():
        raise AIError("프롬프트를 입력하세요.")
    ai_cfg = ai_cfg or load_ai_config()
    if not ai_cfg["api_key"]:
        raise AIError("API 키가 없습니다. config.yaml 의 ai.api_key 를 확인하세요.")
    model = ai_cfg["model"]
    if ai_cfg.get("provider") == "openai":
        if str(model).lower().startswith("claude-"):
            raise AIError(f"OpenAI API 키가 설정되었지만 model 이 '{model}' 입니다.")
        is_reasoning = bool(re.match(r"^(o1|o3|o4|gpt-5)", str(model).lower()))
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if is_reasoning:
            payload["max_completion_tokens"] = 4096
            payload["reasoning_effort"] = ai_cfg["effort"]
        else:
            payload["max_tokens"] = 4096
            payload["temperature"] = 0.8
        try:
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {ai_cfg['api_key']}", "Content-Type": "application/json"},
                json=payload,
                timeout=90,
            )
        except requests.RequestException as e:
            raise AIError(f"OpenAI 네트워크 오류: {e}") from e
        if not r.ok:
            raise AIError(f"OpenAI API 오류({r.status_code}): {r.text}")
        return ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""

    client = make_client(ai_cfg)
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=4096,
            messages=[{"role": "user", "content": prompt}],
        )
        return next((b.text for b in resp.content if b.type == "text"), "")
    except Exception as e:
        raise _friendly(e) from e


DEFAULT_STAGE1_PROMPT = """씨드 키워드: {메인키워드}
생성 개수: {개수}
금지어: {금지어}
이미 발행한 제목(비슷한 주제·키워드 조합은 피하고 새로운 세부 주제를 만들 것):
{기존제목}

너는 네이버 블로그 SEO·콘텐츠 기획 전문가다.
"{메인키워드}"를 검색하는 사람들이 실제로 찾는 서로 다른 주제를 {개수}개 만들어라.
아래 4가지 유형을 골고루 섞어 매 줄이 다른 주제가 되게 구성하라:
1) 세부 제도·절차 키워드 나열형 (예: 음주운전 행정심판 기간 면허취소 인용 비용)
2) 구체적 사건 상황·사례형 (예: 전날 숙취운전 출근길 음주운전, 대리운전 대기 중 주차장 이동 음주운전, 생계형 화물운전직 음주운전)
3) 비교·타임라인·체크리스트형 (예: 음주운전 행정심판 이의신청 차이, 음주운전 단속 적발 후 90일 절차)
4) 실제 검색어·질문형 핵심어 (예: 음주운전 초범 벌금 면허정지 기준, 음주운전 혈중알콜농도 수치 측정 이의)

규칙:
- 모든 줄에는 "{메인키워드}"가 포함되어야 한다.
- 금지어({금지어})는 절대 포함하지 않는다.
- 출력은 주제/키워드 줄만 한 줄에 하나씩 출력한다. 번호나 설명은 쓰지 않는다."""

DEFAULT_STAGE2_PROMPT = """아래 각 주제/키워드 뒤에 자연스럽게 이어 붙일 "뒷말"만 각각 작성하라.

[키워드 목록]
{키워드목록}

[이미 발행한 뒷말 (겹치지 않게 피할 것)]
{기존뒷말}

[규칙]
- 금지어: {금지어} (절대 사용 금지)
- 뒷말은 앞의 주제를 검색한 사람이 다음으로 궁금해할 이야기여야 하며, 앞과 이어 읽으면 자연스러운 한 문장이 되어야 한다.
  예시: "초기에 살필 증거와 절차", "가능성을 가르는 판단 기준은?", "실제 진행 시 자주 묻는 쟁점 정리", "준비 전 체크할 핵심 서류"
- 질문형("~될까?", "~무엇이 다를까?"), 절차형("~단계별 정리"), 비교형("~선택 기준") 등 다양한 어미를 섞어 쓴다.
- 뒷말에는 앞 키워드에 있는 단어와 숫자를 반복하지 않고, 첫 단어는 앞 키워드에 없는 말로 시작한다.
- 모든 뒷말은 서로 다른 단어로 시작하고, 이미 발행한 뒷말과 겹치지 않게 쓴다.
- 장담(무조건, 반드시, 100%) 표현은 쓰지 않는다.
- 출력은 입력된 목록 순서에 맞춰 "뒷말만" 번호(1. 2. ...)와 함께 한 줄에 하나씩 출력한다. 앞 키워드는 반복하지 않는다."""


DEFAULT_REGIONS = [
    "서울", "강남", "서초", "송파", "마포", "영등포", "강서", "노원", "관악", "강동",
    "부산", "해운대", "서면", "사상", "대구", "수성구", "달서구",
    "인천", "부평", "송도", "남동구", "광주", "대전", "유성", "울산", "세종",
    "수원", "용인", "성남", "분당", "고양", "일산", "화성", "동탄", "안산", "안양",
    "부천", "평택", "의정부", "남양주", "시흥", "파주", "김포", "하남", "광명",
    "천안", "아산", "청주", "충주", "전주", "군산", "익산", "여수", "순천", "목포",
    "포항", "구미", "경주", "창원", "김해", "진주", "양산", "춘천", "원주", "강릉", "제주",
]


def _clean_line(s: str) -> str:
    return re.sub(r"^\s*(?:\d+[.)]\s*|[-•*]\s*)", "", s).strip().strip('"\'')


def _has_forbidden(text: str, forbidden: list[str]) -> bool:
    low = text.lower()
    return any(w.lower() in low for w in forbidden if w)


def _valid_suffix(kw_line: str, suffix: str, forbidden: list[str], seen_suffixes: set[str], seen_starts: set[str]) -> bool:
    if not suffix or _has_forbidden(suffix, forbidden):
        return False
    norm = re.sub(r"\s+", " ", suffix).strip()
    if norm in seen_suffixes:
        return False
    first_word = norm.split()[0]
    if re.search(r"\d", first_word):
        return False
    kw_words = {w.lower() for w in kw_line.split()}
    if first_word.lower() in kw_words or first_word.lower() in seen_starts:
        return False
    return True


def _title_tokens(text: str, main_kw: str = "", regions: list[str] | None = None) -> set[str]:
    """지역명과 메인키워드를 제외한 핵심 어절 집합을 뽑아 유사 제목 비교에 사용한다."""
    s = re.sub(r"[^\w\s]", " ", text or "")
    drop = set((main_kw or "").split())
    for r in (regions or DEFAULT_REGIONS):
        drop.add(r)
        drop.add(f"{r}에서")
    tokens = set()
    for w in s.split():
        for d in drop:
            if d and w.startswith(d) and len(w) > len(d):
                w = w[len(d):]
        if w in drop or len(w) < 2:
            continue
        tokens.add(w.lower())
    return tokens


def _is_similar_tokens(cand: set[str], existing: list[set[str]], threshold: float = 0.65) -> bool:
    if not cand:
        return False
    for ex in existing:
        if not ex:
            continue
        inter = len(cand & ex)
        if min(len(cand), len(ex)) < 3:
            if cand == ex:
                return True
        elif inter / min(len(cand), len(ex)) >= threshold:
            return True
    return False


def generate_longtail_titles(
    main_kw: str,
    count: int,
    forbidden: list[str] | None = None,
    used_suffixes: list[str] | None = None,
    used_titles: list[str] | None = None,
    custom_longtails: list[str] | None = None,
    stage1_prompt: str = DEFAULT_STAGE1_PROMPT,
    stage2_prompt: str = DEFAULT_STAGE2_PROMPT,
    use_region_prefix: bool = False,
    regions: list[str] | None = None,
    ai_cfg: dict | None = None,
) -> list[dict]:
    """2단계 롱테일 제목 생성 + 금지어/중복/유사도 필터링.

    반환: [{"full": 전체제목, "kw": 앞키워드, "suffix": 뒷말}, ...]
    """
    ai_cfg = ai_cfg or load_ai_config()
    forb = [w.strip() for w in (forbidden or []) if w.strip()]
    used = {re.sub(r"\s+", " ", s).strip() for s in (used_suffixes or []) if s.strip()}
    reg_pool = [r.strip() for r in (regions or DEFAULT_REGIONS) if r.strip()]
    existing_title_list = [t.strip() for t in (used_titles or []) if t.strip()]
    existing_token_sets = [_title_tokens(t, main_kw, reg_pool) for t in existing_title_list]

    # 1단계: 롱테일 키워드 묶음 확보 (직접 입력 우선, 없으면 AI 자동 생성 + 유사도 필터)
    kw_lines: list[str] = []
    kw_token_sets: list[set[str]] = list(existing_token_sets)
    for line in (custom_longtails or []):
        c = _clean_line(line)
        if c and not _has_forbidden(c, forb) and c not in kw_lines:
            kw_lines.append(c)

    if not kw_lines:
        if not main_kw.strip():
            raise AIError("메인키워드 또는 롱테일 키워드 목록을 입력하세요.")
        recent_titles = "\n".join(existing_title_list[-120:]) if existing_title_list else "(없음)"
        for _ in range(2):
            need = count - len(kw_lines)
            if need <= 0:
                break
            ask_cnt = max(need + 3, int(need * 1.5))
            p1 = (
                (stage1_prompt or DEFAULT_STAGE1_PROMPT)
                .replace("{메인키워드}", main_kw.strip())
                .replace("{개수}", str(ask_cnt))
                .replace("{금지어}", ", ".join(forb) or "(없음)")
                .replace("{기존제목}", recent_titles)
            )
            raw1 = generate_text(p1, ai_cfg)
            for line in raw1.splitlines():
                c = _clean_line(line)
                if not c or _has_forbidden(c, forb):
                    continue
                if main_kw.strip() and not c.startswith(main_kw.strip()):
                    c = f"{main_kw.strip()} {c}"
                toks = _title_tokens(c, main_kw, reg_pool)
                if c not in kw_lines and not _is_similar_tokens(toks, kw_token_sets):
                    kw_lines.append(c)
                    kw_token_sets.append(toks)
                    if len(kw_lines) >= count:
                        break

    kw_lines = kw_lines[:count]
    if not kw_lines:
        raise AIError("유효한 롱테일 키워드를 생성하지 못했습니다. 금지어나 프롬프트를 확인하세요.")

    if use_region_prefix:
        import random
        pool = [r.strip() for r in (regions or DEFAULT_REGIONS) if r.strip()]
        if pool:
            picked_regions: list[str] = []
            while len(picked_regions) < len(kw_lines):
                chunk = list(pool)
                random.shuffle(chunk)
                picked_regions.extend(chunk)
            mixed_lines = []
            for idx, (kw, reg) in enumerate(zip(kw_lines, picked_regions)):
                if kw.startswith(reg):
                    mixed_lines.append(kw)
                    continue
                mode_idx = idx % 4
                if mode_idx == 0:
                    # 유형 A: 지역+키워드 붙여쓰기 앞배치 (강남음주운전 ...)
                    mixed_lines.append(f"{reg}{kw}")
                elif mode_idx == 1:
                    # 유형 B: 자연스러운 지역 문맥형 (부산에서 음주운전 ...)
                    mixed_lines.append(f"{reg}에서 {kw}")
                elif mode_idx == 2:
                    # 유형 C: 지역 띄어쓰기 결합형 (대구 음주운전 ...)
                    mixed_lines.append(f"{reg} {kw}")
                else:
                    # 유형 D: 전국 공통 정보·사례형 (지역명 미삽입)
                    mixed_lines.append(kw)
            kw_lines = mixed_lines

    # 2단계: 각 키워드 묶음에 대한 뒷말 생성 + 유사도/중복 필터링 (부족분 1회 재요청)
    results: dict[int, dict] = {}
    seen_suffixes = set(used)
    seen_starts: set[str] = set()
    seen_full_tokens: list[set[str]] = list(existing_token_sets)

    def _run_stage2(indices: list[int]):
        numbered = "\n".join(f"{pos + 1}. {kw_lines[idx]}" for pos, idx in enumerate(indices))
        used_text = "\n".join(sorted(seen_suffixes)[-120:]) if seen_suffixes else "(없음)"
        p2 = (
            (stage2_prompt or DEFAULT_STAGE2_PROMPT)
            .replace("{키워드목록}", numbered)
            .replace("{기존뒷말}", used_text)
            .replace("{금지어}", ", ".join(forb) or "(없음)")
        )
        raw2 = generate_text(p2, ai_cfg)
        parsed: dict[int, str] = {}
        fallback_seq = []
        for l in raw2.splitlines():
            m = re.match(r"^\s*(\d+)[.)]\s*(.+)$", l)
            if m:
                parsed[int(m.group(1)) - 1] = m.group(2).strip().strip('"\'')
            elif l.strip():
                fallback_seq.append(_clean_line(l))

        for pos, idx in enumerate(indices):
            kw = kw_lines[idx]
            suf = parsed.get(pos) or (fallback_seq[pos] if pos < len(fallback_seq) else "")
            if suf.startswith(kw):
                suf = suf[len(kw):].strip()
            if _valid_suffix(kw, suf, forb, seen_suffixes, seen_starts):
                norm = re.sub(r"\s+", " ", suf).strip()
                full = f"{kw} {norm}"
                full_toks = _title_tokens(full, main_kw, reg_pool)
                if _is_similar_tokens(full_toks, seen_full_tokens, threshold=0.72):
                    continue
                seen_suffixes.add(norm)
                seen_starts.add(norm.split()[0].lower())
                seen_full_tokens.append(full_toks)
                results[idx] = {"full": full, "kw": kw, "suffix": norm}

    _run_stage2(list(range(len(kw_lines))))
    missing = [i for i in range(len(kw_lines)) if i not in results]
    if missing:
        _run_stage2(missing)

    return [results[i] for i in sorted(results)]


def _call(client, ai_cfg: dict, messages: list[dict], use_fallback: bool, system: str = SYSTEM_PREDICT):
    kwargs = dict(
        model=ai_cfg["model"], max_tokens=16000, system=system, messages=messages,
        output_config={"effort": ai_cfg["effort"], "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if use_fallback:  # 정책 거절 시 같은 요청을 서버가 다른 모델로 재시도 (실패 시 refusal 로 끝남)
        kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
    return client.beta.messages.create(**kwargs)


def _friendly(e: Exception) -> AIError:
    import anthropic
    if isinstance(e, anthropic.AuthenticationError):
        return AIError("API 키가 올바르지 않습니다. config.yaml 의 ai.api_key 를 확인하세요.")
    if isinstance(e, anthropic.PermissionDeniedError):
        return AIError("이 API 키로는 해당 모델/기능을 쓸 수 없습니다.")
    if isinstance(e, anthropic.RateLimitError):
        return AIError("요청이 너무 많습니다. 잠시 후 다시 시도하세요.")
    if isinstance(e, anthropic.APIConnectionError):
        return AIError("네트워크 오류입니다. 인터넷 연결을 확인하세요.")
    if isinstance(e, anthropic.APIStatusError):
        return AIError(f"API 오류({e.status_code}): {getattr(e, 'message', e)}")
    return AIError(f"{type(e).__name__}: {e}")


def length_problems(r: dict, platforms, naver_chars: int, ig_chars: int, threads_chars: int = 300) -> list[str]:
    """추정 허용 모드에서 분량이 목표에서 크게 벗어나면 재작성을 요청할 문제 목록."""
    out = []
    if "threads" in platforms and r["threads_post"] and threads_chars:
        n, goal = len(r["threads_post"]), min(threads_chars, THREADS_MAX)
        if n < goal * 0.6:
            out.append(f"threads_post 가 {n}자로 목표 {goal}자보다 많이 짧습니다. 보충해서 늘리세요 (최대 {THREADS_MAX}자)")
    if "naver" in platforms and r["naver_body"] and naver_chars:
        n = len(r["naver_body"])
        if n < naver_chars * 0.8:
            out.append(f"naver_body 가 {n}자로 목표 {naver_chars}자보다 많이 짧습니다. 보충해서 {int(naver_chars * 0.9)}~{int(naver_chars * 1.1)}자로 늘리세요")
        elif n > naver_chars * 1.25:
            out.append(f"naver_body 가 {n}자로 목표 {naver_chars}자보다 많이 깁니다. {int(naver_chars * 0.9)}~{int(naver_chars * 1.1)}자로 줄이세요")
    if "instagram" in platforms and r["instagram_caption"] and ig_chars:
        n = len(re.sub(r"#\w+", "", r["instagram_caption"]).strip())
        if n < ig_chars * 0.6:
            out.append(f"instagram_caption 본문이 해시태그 제외 {n}자로 목표 {ig_chars}자보다 많이 짧습니다. 보충하세요")
        elif n > ig_chars * 1.5:
            out.append(f"instagram_caption 본문이 해시태그 제외 {n}자로 목표 {ig_chars}자보다 많이 깁니다. 줄이세요")
    return out


def generate(topic: str, prompt: str, tone: dict | None, platforms, naver_chars: int = 5500, ig_chars: int = 300,
             keywords: str = "", use_images: bool = True, client=None, ai_cfg: dict | None = None,
             mode: str = DEFAULT_MODE, threads_chars: int = 300, custom_system: str = "") -> dict:
    """결과: {title, naver_body, instagram_caption, notes, unverified, warnings, usage, model}. 실패 시 AIError."""
    import anthropic
    if not prompt.strip():
        raise AIError("주제/프롬프트를 입력하세요.")
    if not platforms:
        raise AIError("작성할 플랫폼을 하나 이상 선택하세요.")
    if mode not in MODES:
        raise AIError(f"알 수 없는 작성 방식: {mode}")
    system = (f"{custom_system.strip()}\n\n{SYSTEM_CUSTOM_SUFFIX}" if custom_system and custom_system.strip()
              else MODES[mode]["system"])
    ai_cfg = ai_cfg or load_ai_config()
    client = client or make_client(ai_cfg)

    content, image_names, warnings = build_content(
        topic, prompt, tone, platforms, naver_chars, ig_chars, keywords, use_images, ai_cfg["max_images"], mode,
        threads_chars)
    messages = [{"role": "user", "content": content}]
    use_fallback = bool(ai_cfg.get("use_fallback", True))
    usage = {"input": 0, "output": 0}

    provider = ai_cfg.get("provider", "anthropic")
    for attempt in range(2):
        if provider == "openai":
            text, step_usage, used_model = _call_openai(ai_cfg, messages, system)
            usage["input"] += step_usage["input"]
            usage["output"] += step_usage["output"]
            assistant_content = text
        else:
            try:
                try:
                    resp = _call(client, ai_cfg, messages, use_fallback, system)
                except anthropic.BadRequestError as e:
                    if use_fallback and "fallback" in str(e).lower():
                        use_fallback = False  # 이 계정/환경이 폴백 파라미터를 거부하면 끄고 재시도
                        resp = _call(client, ai_cfg, messages, False, system)
                        warnings.append("자동 폴백을 지원하지 않아 끄고 실행했습니다")
                    else:
                        raise
            except AIError:
                raise
            except Exception as e:
                raise _friendly(e) from e

            usage["input"] += getattr(resp.usage, "input_tokens", 0) or 0
            usage["output"] += getattr(resp.usage, "output_tokens", 0) or 0
            if resp.stop_reason == "refusal":
                cat = getattr(getattr(resp, "stop_details", None), "category", None)
                raise AIError(f"AI가 이 요청에 대한 작성을 거절했습니다{f' ({cat})' if cat else ''}. 주제나 표현을 바꿔 보세요.")
            if resp.stop_reason == "max_tokens":
                raise AIError("응답이 길이 제한에서 잘렸습니다. 분량을 줄여 다시 시도하세요.")
            text = next((b.text for b in resp.content if b.type == "text"), "")
            used_model = getattr(resp, "model", ai_cfg["model"])
            assistant_content = resp.content

        try:
            data = json.loads(text)
        except ValueError as e:
            raise AIError("AI 응답을 해석하지 못했습니다. 다시 시도하세요.") from e

        result, problems, warns = normalize_result(data, platforms, image_names, mode)
        if mode == "predict":
            problems += length_problems(result, platforms, naver_chars, ig_chars, threads_chars)
        if not problems or attempt == 1:
            warnings += warns  # 마지막 시도의 경고만 사용 (재시도 전 결과의 경고는 버림)
            if problems:
                warnings += [f"확인 필요: {p}" for p in problems]
            result["warnings"] = warnings
            result["usage"] = usage
            result["model"] = used_model
            return result
        # 한 번만 자동 수정 요청 (같은 대화에 이어서)
        messages = messages + [
            {"role": "assistant", "content": assistant_content},
            {"role": "user", "content": "다음 문제를 고쳐서 같은 형식으로 다시 작성하세요: " + "; ".join(problems)},
        ]
    raise AIError("생성에 실패했습니다.")  # 도달하지 않음
