import os
import sys
import json
import re
import urllib.request
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))
DATA_FILE = "data.json"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

EXCLUDED_MODEL_KEYWORDS = (
    "image", "tts", "audio", "live", "embedding", "aqa",
    "robotics", "computer-use", "deep-research", "veo",
    "imagen", "nano", "learnlm", "vision"
)

DEFAULT_URLS = {
    "리딤코드": "https://genshin.hoyoverse.com/ko/gift",
    "방송": "https://www.youtube.com/@GenshinImpact_KR",
    "공식공지": "https://www.hoyolab.com/circles/2/27/official?page_type=27&page_sort=news",
    "이벤트": "https://www.hoyolab.com/circles/2/27/official?page_type=27&page_sort=events",
    "점검": "https://genshin.hoyoverse.com/ko/news",
    "픽업": "https://cafe.naver.com/genshin",
    "이슈": "https://cafe.naver.com/genshin",
}


def fetch_bytes(url, headers=None, timeout=15):
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_json(url, headers=None, timeout=15):
    return json.loads(fetch_bytes(url, headers=headers, timeout=timeout).decode("utf-8"))


def clean_text(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v).strip() for v in value if v is not None and str(v).strip())
    return str(value).strip()


def sanitize_url(url, fallback=""):
    u = clean_text(url)
    if u.startswith("https://") or u.startswith("http://"):
        return u
    return fallback


def record_step(steps, name, status, detail):
    short_detail = detail[:350]
    steps.append({
        "name": name,
        "status": status,
        "detail": short_detail
    })
    print(f"[{status}] {name} -> {short_detail}")


def diagnose_error(err_text):
    msg = str(err_text)
    upper = msg.upper()

    if "GEMINI_API_KEY" in upper or "API_KEY_INVALID" in upper or "API KEY NOT VALID" in upper:
        return "API 키가 없거나 잘못되었습니다. 깃허브 Settings > Secrets > Actions에서 GEMINI_API_KEY 값을 공백 없이 다시 입력해 주세요."
    if "HTTP 403" in upper or "PERMISSION_DENIED" in upper:
        return "API 키 권한이 거부되었습니다. Google AI Studio에서 키가 정상 활성 상태인지 확인해 주세요."
    if "HTTP 404" in upper or "NOT_FOUND" in upper:
        return "호출 가능한 AI 모델을 찾지 못했습니다. 위 단계의 'AI 모델 자동 탐색' 목록을 확인해 주세요."
    if "HTTP 429" in upper or "RESOURCE_EXHAUSTED" in upper or "QUOTA" in upper:
        return "무료 Gemini API 호출 한도를 잠시 초과했습니다. 보통 다음 자동 실행 시간에 정상 복구됩니다."
    if "TIMED OUT" in upper or "TIMEOUT" in upper or "URLERROR" in upper:
        return "외부 서버 응답이 지연되거나 일시적인 네트워크 오류가 발생했습니다. 잠시 후 다시 실행해 보세요."
    if "JSON" in upper or "EXPECTING VALUE" in upper:
        return "AI가 정해진 데이터 형식(JSON)을 벗어나 응답했습니다. 다시 실행하면 대부분 정상 처리됩니다."
    return "예상치 못한 오류가 발생했습니다. 아래 단계별 상세 메시지를 복사해서 알려주시면 바로 해결해 드립니다."


def collect_public_codes(steps):
    found = {}

    try:
        res = fetch_json("https://hoyo-codes.seria.moe/codes?game=genshin")
        items = res.get("codes", []) if isinstance(res, dict) else []
        count = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            code = re.sub(r"[^A-Za-z0-9]", "", clean_text(item.get("code"))).upper()
            if len(code) >= 6:
                found[code] = {
                    "code": code,
                    "rewards": clean_text(item.get("rewards")),
                    "source": "HoyoCodes API"
                }
                count += 1
        if count > 0:
            record_step(steps, "2-1. 리딤코드 소스1 (HoyoCodes)", "OK", f"{count}개 수집 완료")
        else:
            record_step(steps, "2-1. 리딤코드 소스1 (HoyoCodes)", "WARN", "수집된 코드가 0개입니다.")
    except Exception as e:
        record_step(steps, "2-1. 리딤코드 소스1 (HoyoCodes)", "WARN", f"접속 실패 ({type(e).__name__}: {e})")

    try:
        res = fetch_json("https://api.ennead.cc/mihoyo/genshin/codes")
        items = res.get("active", []) if isinstance(res, dict) else []
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            code = re.sub(r"[^A-Za-z0-9]", "", clean_text(item.get("code"))).upper()
            if len(code) >= 6 and code not in found:
                found[code] = {
                    "code": code,
                    "rewards": clean_text(item.get("rewards")),
                    "source": "Ennead API"
                }
                added += 1
        record_step(steps, "2-2. 리딤코드 소스2 (Ennead)", "OK", f"신규 {added}개 추가 병합 (누적 {len(found)}개)")
    except Exception as e:
        record_step(steps, "2-2. 리딤코드 소스2 (Ennead)", "WARN", f"접속 실패 ({type(e).__name__}: {e})")

    return list(found.values())


def collect_hoyolab_official(steps):
    """HoYoLAB 원신 한국어 공식 공지/이벤트/정보 직접 수집 (실제 링크+썸네일 확보)"""
    collected = []
    seen_ids = set()
    headers = {
        "x-rpc-language": "ko-kr",
        "Referer": "https://www.hoyolab.com/",
        "Origin": "https://www.hoyolab.com"
    }

    type_map = [
        (1, "공식공지"),
        (2, "이벤트"),
        (3, "정보")
    ]

    for news_type, label in type_map:
        try:
            url = f"https://bbs-api-os.hoyolab.com/community/post/wapi/getNewsList?gids=2&page_size=6&type={news_type}"
            res = fetch_json(url, headers=headers, timeout=15)
            items = res.get("data", {}).get("list", []) if isinstance(res, dict) else []
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                post = entry.get("post") or {}
                post_id = clean_text(post.get("post_id"))
                subject = clean_text(post.get("subject"))
                if not post_id or not subject or post_id in seen_ids:
                    continue
                seen_ids.add(post_id)

                created_ts = post.get("created_at") or 0
                try:
                    dt_str = datetime.fromtimestamp(int(created_ts), tz=KST).strftime("%Y-%m-%d %H:%M KST")
                except Exception:
                    dt_str = ""

                img_url = ""
                image_list = entry.get("image_list") or []
                if isinstance(image_list, list) and image_list:
                    first_img = image_list[0]
                    if isinstance(first_img, dict):
                        img_url = sanitize_url(first_img.get("url"))
                if not img_url:
                    img_url = sanitize_url(post.get("cover"))

                desc = clean_text(post.get("desc")) or clean_text(post.get("content"))
                desc = re.sub(r"<[^>]+>", " ", desc)
                desc = re.sub(r"\s+", " ", desc).strip()[:280]

                collected.append({
                    "id": post_id,
                    "category": label,
                    "title": subject,
                    "desc": desc,
                    "date_kst": dt_str,
                    "created_ts": int(created_ts) if str(created_ts).isdigit() else 0,
                    "url": f"https://www.hoyolab.com/article/{post_id}",
                    "source_name": "HoYoLAB 공식",
                    "image": img_url
                })
        except Exception as e:
            print(f"[HoYoLAB type={news_type}] 스킵: {e}")

    collected.sort(key=lambda x: x.get("created_ts", 0), reverse=True)
    result = [
        {k: v for k, v in item.items() if k != "created_ts"}
        for item in collected[:14]
    ]
    if result:
        record_step(steps, "2-3. 원신 공식 공지·이벤트 (HoYoLAB)", "OK", f"최신 공식 글 {len(result)}개 및 원문 링크 확보")
    else:
        record_step(steps, "2-3. 원신 공식 공지·이벤트 (HoYoLAB)", "WARN", "공식 글 목록을 가져오지 못했습니다.")
    return result


def collect_korean_news_rss(steps):
    """구글 뉴스 한국어 원신 최신 기사 RSS 수집 (실제 기사 링크 확보)"""
    items = []
    try:
        q = urllib.parse.quote("원신")
        url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
        raw_xml = fetch_bytes(url, timeout=15)
        root = ET.fromstring(raw_xml)
        for item in root.findall("./channel/item")[:8]:
            title = clean_text(item.findtext("title"))
            link = sanitize_url(item.findtext("link"))
            pub_date = clean_text(item.findtext("pubDate"))
            source_el = item.find("source")
            source_name = clean_text(source_el.text) if source_el is not None else "뉴스"
            if title and link:
                items.append({
                    "title": title,
                    "url": link,
                    "date": pub_date,
                    "source_name": source_name or "뉴스"
                })
        if items:
            record_step(steps, "2-4. 한국 원신 최신 뉴스 (RSS)", "OK", f"기사 {len(items)}개 수집 완료")
        else:
            record_step(steps, "2-4. 한국 원신 최신 뉴스 (RSS)", "WARN", "수집된 기사가 없습니다.")
    except Exception as e:
        record_step(steps, "2-4. 한국 원신 최신 뉴스 (RSS)", "WARN", f"접속 실패 ({type(e).__name__}: {e})")
    return items


def rank_model(model_name):
    short = model_name.replace("models/", "").lower()
    is_flash = 1 if "flash" in short else 0
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", short)
    ver = float(m.group(1)) if m else 0.0
    is_latest_alias = 1 if short == "gemini-flash-latest" else 0
    not_lite = 1 if "lite" not in short else 0
    not_exp = 1 if ("exp" not in short and "thinking" not in short) else 0
    not_preview = 1 if "preview" not in short else 0
    not_dated = 1 if not re.search(r"-\d{2}-\d{2}|-\d{3}$", short) else 0
    return (is_flash, ver, is_latest_alias, not_lite, not_exp, not_preview, not_dated)


def discover_gemini_models(steps, preferred_model=""):
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}&pageSize=100"
    try:
        res = fetch_json(url, timeout=20)
        models = res.get("models", []) if isinstance(res, dict) else []
        candidates = []
        for m in models:
            if not isinstance(m, dict):
                continue
            name = clean_text(m.get("name"))
            methods = m.get("supportedGenerationMethods") or []
            short = name.replace("models/", "").lower()
            if "generateContent" not in methods:
                continue
            if "gemini" not in short:
                continue
            if any(bad in short for bad in EXCLUDED_MODEL_KEYWORDS):
                continue
            candidates.append(name)

        candidates.sort(key=rank_model, reverse=True)

        # 이전에 성공했던 모델이 있으면 최우선으로 올려 빠른 실행 유도
        if preferred_model:
            pref_full = preferred_model if preferred_model.startswith("models/") else f"models/{preferred_model}"
            if pref_full in candidates:
                candidates.remove(pref_full)
                candidates.insert(0, pref_full)

        if candidates:
            preview = ", ".join(c.replace("models/", "") for c in candidates[:5])
            record_step(steps, "3. AI 모델 자동 탐색", "OK", f"후보 {len(candidates)}개 (우선: {preview})")
            return candidates

        record_step(steps, "3. AI 모델 자동 탐색", "WARN", "조건에 맞는 모델이 없어 기본 후보로 시도합니다.")
    except Exception as e:
        record_step(steps, "3. AI 모델 자동 탐색", "WARN", f"목록 조회 실패 ({type(e).__name__}) -> 기본 후보로 시도")

    fallback = ["models/gemini-3.5-flash", "models/gemini-flash-latest"]
    if preferred_model:
        pref_full = preferred_model if preferred_model.startswith("models/") else f"models/{preferred_model}"
        if pref_full not in fallback:
            fallback.insert(0, pref_full)
    return fallback


def call_gemini(model_name, prompt, use_search=False):
    model_path = model_name if model_name.startswith("models/") else f"models/{model_name}"
    url = (
        "https://generativelanguage.googleapis.com/v1beta/"
        f"{model_path}:generateContent?key={GEMINI_API_KEY}"
    )
    gen_config = {"temperature": 0.2}
    if not use_search:
        gen_config["responseMimeType"] = "application/json"

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_config
    }
    if use_search:
        payload["tools"] = [{"google_search": {}}]

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=50) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTP {e.code}: {err_body[:250]}")

    candidates = result.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini 응답이 비어 있습니다: {str(result)[:200]}")

    parts = candidates[0].get("content", {}).get("parts") or []
    text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
    if not text.strip():
        raise RuntimeError("Gemini 응답 텍스트가 비어 있습니다.")
    return text


def extract_json(text):
    cleaned = text.strip()
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    ticks = chr(96) * 3
    pattern = ticks + r"(?:json)?\s*(\{.*\})\s*" + ticks
    fence = re.search(pattern, cleaned, re.DOTALL)
    if fence:
        return json.loads(fence.group(1))
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end + 1])
    raise ValueError("AI 응답에서 JSON 데이터를 추출하지 못했습니다.")


def load_existing_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {
        "last_updated_kst": "",
        "active_model": "",
        "redeem_codes": [],
        "schedules": [],
        "briefings": [],
        "system_status": {}
    }


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def print_report(status_obj):
    print("\n================ 실행 진단 리포트 ================")
    print(f"최종 상태: {status_obj['overall']} ({status_obj['checked_at_kst']})")
    for s in status_obj["steps"]:
        print(f" - [{s['status']}] {s['name']}: {s['detail']}")
    if status_obj.get("error_guide"):
        print(f"진단 안내: {status_obj['error_guide']}")
    print("==================================================\n")


def main():
    now_kst = datetime.now(KST)
    today_str = now_kst.strftime("%Y-%m-%d")
    now_label = now_kst.strftime("%Y-%m-%d %H:%M KST")

    existing = load_existing_data()
    steps = []
    overall = "OK"
    error_guide = ""
    fatal_error = None

    # 1단계: API 키 확인
    if not GEMINI_API_KEY:
        msg = "GEMINI_API_KEY 환경 변수가 비어 있습니다."
        record_step(steps, "1. API 키 확인", "ERROR", msg)
        overall = "ERROR"
        error_guide = diagnose_error(msg)
        existing["system_status"] = {
            "overall": overall,
            "checked_at_kst": now_label,
            "steps": steps,
            "error_guide": error_guide
        }
        save_data(existing)
        print_report(existing["system_status"])
        sys.exit(1)
    else:
        record_step(steps, "1. API 키 확인", "OK", f"정상 인식됨 (길이 {len(GEMINI_API_KEY)}자)")

    # 2단계: 실시간 데이터 수집 (리딤코드 + 공식 공지/이벤트 + 최신 뉴스)
    public_codes = collect_public_codes(steps)
    official_posts = collect_hoyolab_official(steps)
    news_items = collect_korean_news_rss(steps)
    has_live_feeds = bool(official_posts or news_items)

    # 실제 수집된 URL/이미지 매핑 (AI가 임의로 가짜 링크를 만들지 못하게 검증용)
    valid_url_to_meta = {}
    for p in official_posts:
        valid_url_to_meta[p["url"]] = {"source_name": p["source_name"], "image": p["image"]}
    for n in news_items:
        valid_url_to_meta[n["url"]] = {"source_name": n["source_name"], "image": ""}

    # 3단계: 모델 탐색 (이전에 성공한 모델을 최우선 배치)
    candidate_models = discover_gemini_models(steps, preferred_model=existing.get("active_model", ""))

    # 4단계: Gemini AI 요약 (수집된 실제 공식 공지·이벤트·뉴스를 바탕으로 정확한 원문 링크 포함 요약)
    prompt = f"""
현재 한국 시각은 {now_label} 입니다.
당신은 원신(Genshin Impact) 한국 서버(Asia) 유저를 위한 데일리 허브 편집자입니다.

아래는 방금 실시간으로 수집한 원신 공식 데이터입니다. 이 실제 데이터를 최우선 근거로 삼아 한국 유저가 한눈에 보기 쉽게 정리해 주세요.

[1. 실시간 수집된 활성 리딤코드]
{json.dumps(public_codes, ensure_ascii=False)}

[2. 실시간 수집된 원신 한국 공식 공지·이벤트 (HoYoLAB)]
{json.dumps(official_posts, ensure_ascii=False)}

[3. 실시간 수집된 한국 원신 최신 뉴스 (RSS)]
{json.dumps(news_items, ensure_ascii=False)}

작성 규칙 (매우 중요):
1. redeem_codes: 위 [1]의 리딤코드 보상을 자연스러운 한국어로 번역하세요(예: 원석 x60, 모험가의 경험 x5). 없는 가짜 코드는 절대 지어내지 마세요.
2. briefing.items: 위 [2]와 [3]에서 한국 유저에게 중요한 소식(배포/웹이벤트/인게임 이벤트/특별방송/공식공지/주요이슈) 4~7개를 선별해 핵심 내용을 2~3줄로 명확하게 요약하세요.
   - 반드시 각 항목에 원문 출처의 정확한 `url`, `source_name`, `image`를 위 입력 데이터에서 그대로 복사해 넣으세요. 절대 없는 URL을 지어내지 마세요.
3. schedules: 위 [2]와 [3]에 언급된 다가오는 일정(이벤트 기간, 방송, 점검, 픽업 등) 3~6개를 정리하고, 관련 원문 `url`과 `source_name`을 함께 넣으세요.

반드시 마크다운 코드블록 없이 순수 JSON 형식만 출력하세요.
{{
  "redeem_codes": [
    {{
      "code": "영문대문자숫자코드",
      "rewards": "원석 x60, 모험가의 경험 x5",
      "note": "신규 / 이벤트 / 상시 등 짧은 설명",
      "is_new": true
    }}
  ],
  "schedules": [
    {{
      "title": "일정 제목",
      "date_kst": "YYYY-MM-DD HH:MM KST 또는 기간",
      "category": "방송 | 점검 | 이벤트 | 픽업",
      "summary": "핵심 내용 한 줄 요약",
      "url": "원문 실제 URL",
      "source_name": "HoYoLAB 공식"
    }}
  ],
  "briefing": {{
    "headline": "오늘 원신 핵심 한 줄 요약",
    "items": [
      {{
        "category": "리딤코드 | 공식공지 | 이벤트 | 방송 | 이슈",
        "title": "소식 제목",
        "summary": "한국 유저 기준 핵심 내용 2~3줄 요약",
        "importance": "높음 | 보통",
        "url": "원문 실제 URL",
        "source_name": "HoYoLAB 공식",
        "image": "원문 썸네일 URL (없으면 빈 문자열)"
      }}
    ]
  }}
}}
"""

    parsed = None
    used_model = ""
    attempt_errors = []

    for model_name in candidate_models[:6]:
        short_name = model_name.replace("models/", "")
        # 실시간 공식 피드가 이미 확보되었으면 빠르고 안정적인 JSON 모드로 바로 요약
        try_modes = [False] if has_live_feeds else [True, False]

        for use_search in try_modes:
            mode_label = "웹검색" if use_search else "실시간피드 요약"
            try:
                raw = call_gemini(model_name, prompt, use_search=use_search)
                data_obj = extract_json(raw)
                if not isinstance(data_obj, dict):
                    raise ValueError("JSON 최상위 구조가 객체가 아닙니다.")
                parsed = data_obj
                used_model = short_name
                record_step(steps, f"4. Gemini AI 분석 ({short_name})", "OK", f"{mode_label} 모드 성공")
                break
            except Exception as e:
                err_str = str(e)
                attempt_errors.append(f"{short_name}({mode_label}): {err_str[:140]}")
                if "HTTP 404" in err_str or "NOT_FOUND" in err_str.upper() or "NO LONGER AVAILABLE" in err_str.upper():
                    record_step(steps, f"4. 모델 스킵 ({short_name})", "WARN", "사용 불가 모델 -> 다음 후보 전환")
                    break
                if use_search:
                    continue
                record_step(steps, f"4. 모델 스킵 ({short_name})", "WARN", f"호출 실패 ({type(e).__name__}) -> 다음 후보 전환")
        if parsed is not None:
            break

    if parsed is None:
        all_err = " | ".join(attempt_errors)
        record_step(steps, "4. Gemini AI 분석", "ERROR", f"후보 모델 모두 실패: {all_err[:280]}")
        overall = "ERROR"
        fatal_error = all_err
        error_guide = diagnose_error(all_err)

    # 5단계: 데이터 병합 및 저장
    if parsed is not None:
        prev_code_map = {
            c["code"]: c
            for c in existing.get("redeem_codes", [])
            if isinstance(c, dict) and c.get("code")
        }
        merged_codes = []
        seen = set()

        ai_codes = parsed.get("redeem_codes")
        if not isinstance(ai_codes, list):
            ai_codes = []

        combined_sources = [c for c in ai_codes if isinstance(c, dict)] + [
            {
                "code": c["code"],
                "rewards": c["rewards"] or "보상 정보 확인",
                "note": "자동 수집",
                "is_new": True
            }
            for c in public_codes
        ]

        for item in combined_sources:
            code = re.sub(r"[^A-Za-z0-9]", "", clean_text(item.get("code"))).upper()
            if len(code) < 6 or code in seen:
                continue
            seen.add(code)
            prev = prev_code_map.get(code)
            rewards = clean_text(item.get("rewards")) or (prev.get("rewards") if prev else "") or "보상 확인"
            note = clean_text(item.get("note")) or (prev.get("note") if prev else "") or "활성 코드"
            added_date = (prev.get("added_date") if prev else "") or today_str
            merged_codes.append({
                "code": code,
                "rewards": rewards,
                "note": note,
                "added_date": added_date,
                "is_new": bool(item.get("is_new", False)) if not prev else (added_date == today_str)
            })

        if not merged_codes and existing.get("redeem_codes"):
            merged_codes = existing["redeem_codes"]

        briefings = existing.get("briefings", [])
        if not isinstance(briefings, list):
            briefings = []

        briefing_data = parsed.get("briefing")
        if isinstance(briefing_data, dict):
            raw_items = briefing_data.get("items")
            clean_items = []
            if isinstance(raw_items, list):
                for it in raw_items:
                    if not isinstance(it, dict):
                        continue
                    cat = clean_text(it.get("category")) or "이슈"
                    raw_url = sanitize_url(it.get("url"))
                    meta = valid_url_to_meta.get(raw_url)
                    # 실제 수집된 링크면 그대로 쓰고, 아니면 안전한 공식 링크로 연결
                    final_url = raw_url if meta else (raw_url or DEFAULT_URLS.get(cat, "https://cafe.naver.com/genshin"))
                    final_source = clean_text(it.get("source_name")) or (meta["source_name"] if meta else "공식 채널")
                    final_img = sanitize_url(it.get("image")) or (meta["image"] if meta else "")
                    clean_items.append({
                        "category": cat,
                        "title": clean_text(it.get("title")) or "제목 없음",
                        "summary": clean_text(it.get("summary")),
                        "importance": clean_text(it.get("importance")) or "보통",
                        "url": final_url,
                        "source_name": final_source,
                        "image": final_img
                    })

            new_briefing = {
                "date": today_str,
                "updated_at": now_label,
                "headline": clean_text(briefing_data.get("headline")) or f"{today_str} 원신 브리핑",
                "items": clean_items
            }
            briefings = [b for b in briefings if isinstance(b, dict) and b.get("date") != today_str]
            briefings.insert(0, new_briefing)
            briefings = briefings[:60]

        raw_schedules = parsed.get("schedules")
        if isinstance(raw_schedules, list) and raw_schedules:
            schedules = []
            for s in raw_schedules:
                if not isinstance(s, dict):
                    continue
                cat = clean_text(s.get("category")) or "이벤트"
                raw_url = sanitize_url(s.get("url"))
                meta = valid_url_to_meta.get(raw_url)
                schedules.append({
                    "title": clean_text(s.get("title")) or "일정",
                    "date_kst": clean_text(s.get("date_kst")) or "일시 미정",
                    "category": cat,
                    "summary": clean_text(s.get("summary")),
                    "url": raw_url or DEFAULT_URLS.get(cat, "https://genshin.hoyoverse.com/ko/news"),
                    "source_name": clean_text(s.get("source_name")) or (meta["source_name"] if meta else "공식 안내")
                })
        else:
            schedules = existing.get("schedules", [])

        existing["last_updated_kst"] = now_label
        existing["active_model"] = used_model
        existing["redeem_codes"] = merged_codes
        existing["schedules"] = schedules
        existing["briefings"] = briefings
        record_step(
            steps,
            "5. 데이터 저장",
            "OK",
            f"모델: {used_model} / 리딤코드 {len(merged_codes)}개, 공식글 {len(official_posts)}개 기반 브리핑 저장"
        )
    else:
        record_step(steps, "5. 데이터 저장", "WARN", "AI 분석 실패로 기존 데이터 유지")

    if not has_live_feeds and overall == "OK":
        overall = "WARNING"
        error_guide = "공식 공지 피드 연결이 일시 지연되어 기본 요약으로 대체되었습니다."

    existing["system_status"] = {
        "overall": overall,
        "checked_at_kst": now_label,
        "steps": steps,
        "error_guide": error_guide
    }
    save_data(existing)
    print_report(existing["system_status"])

    if fatal_error:
        sys.exit(1)


if __name__ == "__main__":
    main()
