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


def make_short_keyword(title):
    """카페 내부 검색이 잘 걸리도록 제목에서 불필요한 괄호/기호를 제거해 핵심 2어절 추출"""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|《[^》]*》|«[^»]*»|「|」|『|』|['\"“”‘’!?,.:~·]", " ", clean_text(title))
    words = [w for w in s.split() if len(w) >= 2 and w not in ("원신", "안내", "공지", "이벤트", "업데이트", "진행", "개최")]
    if words:
        return " ".join(words[:2])
    return clean_text(title)[:15]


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
    """HoYoLAB 원신 한국어 공식 공지/이벤트/정보 폭넓게 수집 (진행중 픽업·이벤트 원문 확보)"""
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
            url = f"https://bbs-api-os.hoyolab.com/community/post/wapi/getNewsList?gids=2&page_size=15&type={news_type}"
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
    result = []
    for idx, item in enumerate(collected[:25], start=1):
        clean_item = {k: v for k, v in item.items() if k != "created_ts"}
        clean_item["ref_id"] = f"H{idx}"
        result.append(clean_item)

    if result:
        record_step(steps, "2-3. 원신 공식 공지·이벤트 (HoYoLAB)", "OK", f"최신 공식 원문 {len(result)}개 확보 (진행중 이벤트·기원 포함)")
    else:
        record_step(steps, "2-3. 원신 공식 공지·이벤트 (HoYoLAB)", "WARN", "공식 글 목록을 가져오지 못했습니다.")
    return result


def collect_naver_official_cafe(steps, saved_club_id=""):
    """원신 공식 네이버 카페(cafe.naver.com/genshin) clubId 확보 및 공식 공지 글 수집 시도"""
    club_id = clean_text(saved_club_id)
    cafe_headers = {
        "Referer": "https://cafe.naver.com/genshin",
        "Origin": "https://cafe.naver.com"
    }

    # 1) clubId 자동 조회
    if not club_id:
        try:
            gate = fetch_json(
                "https://apis.naver.com/cafe-web/cafe2/CafeGateInfo.json?cluburl=genshin",
                headers=cafe_headers,
                timeout=12
            )
            cid = gate.get("message", {}).get("result", {}).get("cafeInfoView", {}).get("cafeId")
            if cid:
                club_id = str(cid)
        except Exception:
            pass

    if not club_id:
        try:
            html = fetch_bytes("https://cafe.naver.com/genshin", timeout=12).decode("utf-8", errors="ignore")
            m = re.search(r'(?:g_sClubId\s*=\s*"|clubid=)(\d{6,10})', html, re.IGNORECASE)
            if m:
                club_id = m.group(1)
        except Exception:
            pass

    # 2) 공식 게시판 글 직접 수집 시도 (가능한 경우 정확한 글번호 URL 확보)
    cafe_posts = []
    if club_id:
        try:
            list_url = (
                "https://apis.naver.com/cafe-web/cafe2/ArticleListV2dot1.json"
                f"?search.clubid={club_id}&search.page=1&userDisplay=30&search.boardtype=L"
            )
            res = fetch_json(list_url, headers=cafe_headers, timeout=12)
            raw_list = res.get("message", {}).get("result", {}).get("articleList", [])
            official_menu_kw = ("공지", "이벤트", "업데이트", "안내", "소식", "방송", "개발자", "기원")
            idx = 0
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                aid = clean_text(item.get("articleId"))
                subject = clean_text(item.get("subject"))
                menu_name = clean_text(item.get("menuName"))
                writer = clean_text(item.get("writerNickname"))
                is_notice = bool(item.get("notice")) or any(k in menu_name for k in official_menu_kw) or ("페이몬" in writer) or ("GM" in writer.upper())
                if not aid or not subject or not is_notice:
                    continue
                idx += 1
                ts = item.get("writeDateTimestamp") or 0
                try:
                    dt_str = datetime.fromtimestamp(int(ts) / 1000, tz=KST).strftime("%Y-%m-%d %H:%M KST")
                except Exception:
                    dt_str = ""
                cafe_posts.append({
                    "ref_id": f"C{idx}",
                    "category": "공식공지" if "공지" in menu_name else ("이벤트" if "이벤트" in menu_name else "소식"),
                    "title": subject,
                    "desc": f"[{menu_name}] {subject}",
                    "date_kst": dt_str,
                    "url": f"https://cafe.naver.com/genshin/{aid}",
                    "source_name": "공식 네이버 카페",
                    "image": sanitize_url(item.get("representImage"))
                })
                if len(cafe_posts) >= 8:
                    break
        except Exception as e:
            print(f"[Naver Cafe 글목록] 스킵: {e}")

    if club_id and cafe_posts:
        record_step(steps, "2-4. 공식 네이버 카페 연동", "OK", f"카페 ID({club_id}) 확인 및 공식 글 {len(cafe_posts)}개 직접 링크 확보")
    elif club_id:
        record_step(steps, "2-4. 공식 네이버 카페 연동", "OK", f"카페 ID({club_id}) 확보 -> 카페 내부 바로 검색 링크 활성화")
    else:
        record_step(steps, "2-4. 공식 네이버 카페 연동", "WARN", "카페 ID 자동 조회 실패 (해외 서버 제한 가능성)")

    return club_id, cafe_posts


def collect_korean_news_rss(steps):
    items = []
    try:
        q = urllib.parse.quote("원신")
        url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
        raw_xml = fetch_bytes(url, timeout=15)
        root = ET.fromstring(raw_xml)
        for idx, item in enumerate(root.findall("./channel/item")[:8], start=1):
            title = clean_text(item.findtext("title"))
            link = sanitize_url(item.findtext("link"))
            pub_date = clean_text(item.findtext("pubDate"))
            source_el = item.find("source")
            source_name = clean_text(source_el.text) if source_el is not None else "뉴스"
            if title and link:
                items.append({
                    "ref_id": f"N{idx}",
                    "title": title,
                    "url": link,
                    "date_kst": pub_date,
                    "source_name": source_name or "뉴스",
                    "image": ""
                })
        if items:
            record_step(steps, "2-5. 한국 원신 최신 뉴스 (RSS)", "OK", f"기사 {len(items)}개 수집 완료")
        else:
            record_step(steps, "2-5. 한국 원신 최신 뉴스 (RSS)", "WARN", "수집된 기사가 없습니다.")
    except Exception as e:
        record_step(steps, "2-5. 한국 원신 최신 뉴스 (RSS)", "WARN", f"접속 실패 ({type(e).__name__}: {e})")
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
        "cafe_club_id": "",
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

    # 2단계: 실시간 데이터 수집
    public_codes = collect_public_codes(steps)
    official_posts = collect_hoyolab_official(steps)
    cafe_club_id, cafe_posts = collect_naver_official_cafe(steps, saved_club_id=existing.get("cafe_club_id", ""))
    news_items = collect_korean_news_rss(steps)

    all_sources = official_posts + cafe_posts + news_items
    has_live_feeds = bool(all_sources)

    # ref_id -> 실제 원문 메타데이터 매핑 (가짜 링크/메인페이지 방지용)
    ref_map = {}
    prompt_sources = []
    for src in all_sources:
        rid = src["ref_id"]
        ref_map[rid] = {
            "url": src["url"],
            "source_name": src["source_name"],
            "image": src.get("image", ""),
            "title": src["title"]
        }
        prompt_sources.append({
            "ref_id": rid,
            "source": src["source_name"],
            "category": src.get("category", "뉴스"),
            "date_kst": src.get("date_kst", ""),
            "title": src["title"],
            "desc": src.get("desc", "")
        })

    # 3단계: 모델 탐색
    candidate_models = discover_gemini_models(steps, preferred_model=existing.get("active_model", ""))

    # 4단계: Gemini AI 요약 (반드시 실제 근거 글의 ref_id를 지정하도록 강제)
    prompt = f"""
현재 한국 시각은 {now_label} 입니다.
당신은 원신(Genshin Impact) 한국 서버(Asia) 유저를 위한 데일리 허브 편집자입니다.

아래는 방금 실시간으로 수집한 실제 원신 데이터입니다.

[1. 실시간 활성 리딤코드]
{json.dumps(public_codes, ensure_ascii=False)}

[2. 실시간 수집된 원문 게시글 목록 (고유번호 ref_id 포함)]
{json.dumps(prompt_sources, ensure_ascii=False)}

매우 중요한 작성 규칙:
1. redeem_codes: 위 [1]의 리딤코드 보상을 자연스러운 한국어로 번역하세요(예: 원석 x60, 모험가의 경험 x5). 없는 코드는 지어내지 마세요.
2. briefing.items: 위 [2]에서 한국 유저에게 중요한 소식(배포/웹이벤트/인게임 이벤트/픽업기원/특별방송/공식공지/주요이슈) 5~8개를 선별해 핵심 내용을 2~3줄로 요약하세요.
   - 반드시 각 항목의 근거가 된 글의 `ref_id` (예: "H1", "C2", "N1")를 정확히 기재하세요.
   - `cafe_keyword`: 공식 네이버 카페에서 관련 글을 바로 찾을 때 쓸 **짧은 핵심 단어 1~2개**만 적으세요 (예: "특별 방송", "기원", "웹이벤트" 등. 문장 금지).
3. schedules: 위 [2]의 실제 게시글 안에 언급된 진행 중이거나 다가오는 일정(픽업 기원, 이벤트, 특별 방송, 점검 등) 4~6개를 정리하세요.
   - **반드시 위 [2]에 실제 근거 게시글이 있는 일정만 작성하고, 그 글의 `ref_id`를 정확히 기재하세요.** 근거 글(`ref_id`)이 없는 일정은 절대 추측해서 지어내지 마세요!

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
      "ref_id": "H3",
      "title": "일정 제목",
      "date_kst": "YYYY-MM-DD HH:MM KST 또는 기간",
      "category": "방송 | 점검 | 이벤트 | 픽업",
      "summary": "핵심 내용 한 줄 요약",
      "cafe_keyword": "핵심단어 1~2개"
    }}
  ],
  "briefing": {{
    "headline": "오늘 원신 핵심 한 줄 요약",
    "items": [
      {{
        "ref_id": "H1",
        "category": "리딤코드 | 공식공지 | 이벤트 | 방송 | 이슈",
        "title": "소식 제목",
        "summary": "한국 유저 기준 핵심 내용 2~3줄 요약",
        "importance": "높음 | 보통",
        "cafe_keyword": "핵심단어 1~2개"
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

    # 5단계: ref_id 기반 정확한 원문 URL 매핑 및 저장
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
                    rid = clean_text(it.get("ref_id")).upper()
                    meta = ref_map.get(rid)
                    title = clean_text(it.get("title")) or (meta["title"] if meta else "제목 없음")
                    kw = clean_text(it.get("cafe_keyword")) or make_short_keyword(title)
                    clean_items.append({
                        "category": clean_text(it.get("category")) or "이슈",
                        "title": title,
                        "summary": clean_text(it.get("summary")),
                        "importance": clean_text(it.get("importance")) or "보통",
                        "url": meta["url"] if meta else "",
                        "source_name": meta["source_name"] if meta else "",
                        "image": meta["image"] if meta else "",
                        "cafe_keyword": kw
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
                rid = clean_text(s.get("ref_id")).upper()
                meta = ref_map.get(rid)
                title = clean_text(s.get("title")) or (meta["title"] if meta else "일정")
                kw = clean_text(s.get("cafe_keyword")) or make_short_keyword(title)
                schedules.append({
                    "title": title,
                    "date_kst": clean_text(s.get("date_kst")) or "일시 미정",
                    "category": clean_text(s.get("category")) or "이벤트",
                    "summary": clean_text(s.get("summary")),
                    "url": meta["url"] if meta else "",
                    "source_name": meta["source_name"] if meta else "",
                    "cafe_keyword": kw
                })
        else:
            schedules = existing.get("schedules", [])

        existing["last_updated_kst"] = now_label
        existing["active_model"] = used_model
        if cafe_club_id:
            existing["cafe_club_id"] = cafe_club_id
        existing["redeem_codes"] = merged_codes
        existing["schedules"] = schedules
        existing["briefings"] = briefings

        linked_sched = sum(1 for s in schedules if s.get("url"))
        record_step(
            steps,
            "5. 데이터 저장",
            "OK",
            f"모델: {used_model} / 리딤코드 {len(merged_codes)}개, 원문연결 일정 {linked_sched}/{len(schedules)}건 저장"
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
