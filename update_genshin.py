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

WEAPON_BANNER_KEYWORDS = (
    "신의 주조", "무기 이벤트", "무기 기원", "epitome", "weapon"
)

IMAGE_EXT_RE = re.compile(
    r"https?://[^\s\"'<>\\)]+?\.(?:png|jpe?g|webp|gif)(?:\?[^\s\"'<>\\)]*)?",
    re.IGNORECASE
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


def is_weapon_banner(*texts):
    joined = " ".join(clean_text(t) for t in texts).lower()
    return any(k in joined for k in WEAPON_BANNER_KEYWORDS)


def parse_to_kst_dt(val):
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts > 1e12:
            ts /= 1000.0
        if ts > 1e8:
            try:
                return datetime.fromtimestamp(ts, tz=KST)
            except Exception:
                return None
        return None

    s = str(val).strip()
    if s.isdigit():
        return parse_to_kst_dt(int(s))

    iso_try = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_try)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except Exception:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=KST)
        except Exception:
            continue
    return None


def collect_images_recursive(obj, out_list):
    """중첩된 JSON/문자열에서 등장 순서대로 이미지 URL을 모두 수집"""
    if obj is None:
        return
    if isinstance(obj, str):
        s = obj.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                parsed = json.loads(s)
                collect_images_recursive(parsed, out_list)
                return
            except Exception:
                pass
        for m in IMAGE_EXT_RE.findall(s):
            u = sanitize_url(m)
            if u and u not in out_list:
                out_list.append(u)
        for m in re.findall(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', s, re.IGNORECASE):
            u = sanitize_url(m)
            if u and u not in out_list:
                out_list.append(u)
    elif isinstance(obj, list):
        for elem in obj:
            collect_images_recursive(elem, out_list)
    elif isinstance(obj, dict):
        for k in ("image", "url", "cover", "icon", "img"):
            if k in obj and isinstance(obj[k], str):
                u = sanitize_url(obj[k])
                if u and IMAGE_EXT_RE.search(u) and u not in out_list:
                    out_list.append(u)
        for v in obj.values():
            if isinstance(v, (dict, list, str)):
                collect_images_recursive(v, out_list)


def extract_hoyolab_content(raw_content):
    """HoYoLAB 게시글 본문에서 텍스트와 모든 이미지 URL을 순서대로 추출"""
    if not raw_content:
        return "", []
    text_parts = []
    images = []
    raw_str = str(raw_content).strip()

    try:
        parsed = json.loads(raw_str)
        if isinstance(parsed, list):
            for op in parsed:
                if not isinstance(op, dict):
                    continue
                ins = op.get("insert")
                if isinstance(ins, str):
                    text_parts.append(ins)
            collect_images_recursive(parsed, images)
            cleaned = re.sub(r"\s+", " ", "".join(text_parts)).strip()
            return cleaned[:1000], images
    except Exception:
        pass

    collect_images_recursive(raw_str, images)
    cleaned = re.sub(r"<[^>]+>", " ", raw_str)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:1000], images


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


def collect_pickup_calendar(steps, now_kst):
    active_banners = []
    try:
        res = fetch_json("https://api.ennead.cc/mihoyo/genshin/calendar", timeout=15)
        raw_items = []
        if isinstance(res, dict):
            for key in ("banners", "character_banners", "events", "current", "active"):
                val = res.get(key)
                if isinstance(val, list):
                    raw_items.extend(val)
        elif isinstance(res, list):
            raw_items = res

        seen_titles = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            title = clean_text(item.get("name") or item.get("title") or item.get("banner_name"))
            btype = clean_text(item.get("type") or item.get("category") or item.get("type_name"))
            img = sanitize_url(item.get("image") or item.get("banner") or item.get("image_url") or item.get("img"))
            chars = item.get("characters") or item.get("featured") or []
            if isinstance(chars, list):
                char_names = [
                    clean_text(c.get("name") if isinstance(c, dict) else c)
                    for c in chars if c
                ]
                char_names = [c for c in char_names if c]
            else:
                char_names = []

            if not title or title in seen_titles:
                continue
            if is_weapon_banner(title, btype):
                continue

            looks_like_wish = (
                "wish" in btype.lower()
                or "banner" in btype.lower()
                or "기원" in title
                or "기원" in btype
                or "character" in btype.lower()
                or bool(char_names)
            )
            if not looks_like_wish:
                continue

            start_dt = parse_to_kst_dt(item.get("start_time") or item.get("start") or item.get("begin_time"))
            end_dt = parse_to_kst_dt(item.get("end_time") or item.get("end"))

            if end_dt and end_dt < now_kst:
                continue
            if start_dt and start_dt > now_kst + timedelta(hours=12):
                continue

            seen_titles.add(title)
            period_str = ""
            if start_dt and end_dt:
                period_str = f"{start_dt.strftime('%Y-%m-%d %H:%M')} ~ {end_dt.strftime('%Y-%m-%d %H:%M')} KST"
            elif end_dt:
                period_str = f"~ {end_dt.strftime('%Y-%m-%d %H:%M')} KST 종료"

            active_banners.append({
                "ref_id": f"B{len(active_banners) + 1}",
                "title": title,
                "characters": char_names,
                "period_text": period_str,
                "end_iso": end_dt.isoformat() if end_dt else "",
                "image": img,
                "images": [img] if img else [],
                "url": sanitize_url(item.get("url") or item.get("link")),
                "source_name": "실시간 기원 캘린더"
            })

        if active_banners:
            record_step(steps, "2-3. 픽업 기원 캘린더 (Ennead)", "OK", f"진행 중 캐릭터 기원 {len(active_banners)}개 확보")
        else:
            record_step(steps, "2-3. 픽업 기원 캘린더 (Ennead)", "OK", "캘린더 응답 확인 -> HoYoLAB 공식 기원 공지와 교차 분석 진행")
    except Exception as e:
        record_step(steps, "2-3. 픽업 기원 캘린더 (Ennead)", "WARN", f"캘린더 접속 스킵 ({type(e).__name__}) -> HoYoLAB 공식 기원 공지로 자동 대체")

    return active_banners


def collect_hoyolab_official(steps):
    """HoYoLAB 원신 한국어 공식 공지/이벤트/기원 글 수집 + 본문 내 모든 이미지 추출"""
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
            url = f"https://bbs-api-os.hoyolab.com/community/post/wapi/getNewsList?gids=2&page_size=20&type={news_type}"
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

                all_imgs = []
                image_list = entry.get("image_list") or []
                if isinstance(image_list, list):
                    for img_obj in image_list:
                        if isinstance(img_obj, dict):
                            u = sanitize_url(img_obj.get("url"))
                            if u and u not in all_imgs:
                                all_imgs.append(u)
                cover_url = sanitize_url(post.get("cover"))
                if cover_url and cover_url not in all_imgs:
                    all_imgs.append(cover_url)

                desc = clean_text(post.get("desc")) or clean_text(post.get("content"))
                desc_text, _ = extract_hoyolab_content(desc)

                collected.append({
                    "post_id": post_id,
                    "category": label,
                    "title": subject,
                    "desc": desc_text[:300],
                    "date_kst": dt_str,
                    "created_ts": int(created_ts) if str(created_ts).isdigit() else 0,
                    "url": f"https://www.hoyolab.com/article/{post_id}",
                    "source_name": "HoYoLAB 공식",
                    "image": all_imgs[0] if all_imgs else "",
                    "images": all_imgs
                })
        except Exception as e:
            print(f"[HoYoLAB type={news_type}] 스킵: {e}")

    collected.sort(key=lambda x: x.get("created_ts", 0), reverse=True)
    result = []
    wish_posts = []

    for idx, item in enumerate(collected[:35], start=1):
        rid = f"H{idx}"
        entry = {
            "ref_id": rid,
            "post_id": item["post_id"],
            "category": item["category"],
            "title": item["title"],
            "desc": item["desc"],
            "date_kst": item["date_kst"],
            "url": item["url"],
            "source_name": item["source_name"],
            "image": item["image"],
            "images": list(item["images"])
        }
        result.append(entry)

        title = entry["title"]
        is_wish_post = (
            ("기원" in title or "확률 UP" in title or "확률 up" in title.lower())
            and not is_weapon_banner(title)
        )
        if is_wish_post and len(wish_posts) < 6:
            wish_posts.append(entry)

    enriched_cnt = 0
    total_wish_imgs = 0
    for wp in wish_posts:
        try:
            full_url = f"https://bbs-api-os.hoyolab.com/community/post/wapi/getPostFull?post_id={wp['post_id']}"
            full_res = fetch_json(full_url, headers=headers, timeout=12)
            full_data = full_res.get("data") or {}
            full_post_wrapper = full_data.get("post") or {}
            full_post = full_post_wrapper.get("post") if isinstance(full_post_wrapper.get("post"), dict) else full_post_wrapper

            raw_body = (
                full_post.get("content")
                or full_post.get("structured_content")
                or full_post.get("multi_language_content")
                or full_data
            )
            full_text, extra_imgs = extract_hoyolab_content(raw_body)
            if full_text:
                wp["detail_text"] = full_text[:950]
                wp["desc"] = full_text[:450]
                enriched_cnt += 1

            if extra_imgs:
                merged = list(wp["images"])
                for u in extra_imgs:
                    if u not in merged:
                        merged.append(u)
                wp["images"] = merged
                if not wp["image"]:
                    wp["image"] = merged[0]
            total_wish_imgs += len(wp["images"])
        except Exception as e:
            print(f"[HoYoLAB getPostFull {wp['post_id']}] 스킵: {e}")

    if result:
        record_step(
            steps,
            "2-4. 원신 공식 공지·기원 (HoYoLAB)",
            "OK",
            f"공식 원문 {len(result)}개 (기원 공지 {len(wish_posts)}개 · 추출 이미지 {total_wish_imgs}장)"
        )
    else:
        record_step(steps, "2-4. 원신 공식 공지·기원 (HoYoLAB)", "WARN", "공식 글 목록을 가져오지 못했습니다.")

    return result, wish_posts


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
                    "image": "",
                    "images": []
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
        with urllib.request.urlopen(req, timeout=55) as resp:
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
        "pickup_banners": [],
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

    public_codes = collect_public_codes(steps)
    calendar_banners = collect_pickup_calendar(steps, now_kst)
    official_posts, wish_posts = collect_hoyolab_official(steps)
    news_items = collect_korean_news_rss(steps)

    has_live_feeds = bool(official_posts or news_items or calendar_banners)

    ref_map = {}
    for b in calendar_banners:
        ref_map[b["ref_id"]] = {
            "url": b["url"],
            "source_name": b["source_name"],
            "image": b["image"],
            "images": b.get("images") or ([b["image"]] if b["image"] else []),
            "title": b["title"],
            "end_iso": b["end_iso"],
            "period_text": b["period_text"]
        }

    prompt_sources = []
    for src in official_posts[:25] + news_items:
        rid = src["ref_id"]
        ref_map[rid] = {
            "url": src["url"],
            "source_name": src["source_name"],
            "image": src.get("image", ""),
            "images": src.get("images") or ([src["image"]] if src.get("image") else []),
            "title": src["title"],
            "end_iso": "",
            "period_text": ""
        }
        prompt_sources.append({
            "ref_id": rid,
            "source": src["source_name"],
            "category": src.get("category", "뉴스"),
            "date_kst": src.get("date_kst", ""),
            "title": src["title"],
            "desc": src.get("desc", "")
        })

    pickup_candidates = []
    for b in calendar_banners:
        pickup_candidates.append({
            "ref_id": b["ref_id"],
            "source": "Ennead 캘린더",
            "title": b["title"],
            "characters": b["characters"],
            "period_text": b["period_text"],
            "end_iso": b["end_iso"],
            "images": b.get("images") or []
        })
    for wp in wish_posts:
        ref_map[wp["ref_id"]] = {
            "url": wp["url"],
            "source_name": wp["source_name"],
            "image": wp.get("image", ""),
            "images": wp.get("images") or ([wp["image"]] if wp.get("image") else []),
            "title": wp["title"],
            "end_iso": "",
            "period_text": ""
        }
        pickup_candidates.append({
            "ref_id": wp["ref_id"],
            "source": "HoYoLAB 공식 기원 공지",
            "date_kst": wp["date_kst"],
            "title": wp["title"],
            "detail_text": wp.get("detail_text") or wp.get("desc", ""),
            "images": wp.get("images") or []
        })

    candidate_models = discover_gemini_models(steps, preferred_model=existing.get("active_model", ""))

    prompt = f"""
현재 한국 시각은 {now_label} 입니다.
당신은 원신(Genshin Impact) 한국 서버(Asia) 유저를 위한 데일리 허브 편집자입니다.

아래 실시간 수집 데이터를 바탕으로 한국 유저에게 딱 맞게 정리해 주세요.

[1. 실시간 활성 리딤코드]
{json.dumps(public_codes, ensure_ascii=False)}

[2. 캐릭터 픽업 기원 후보 (캘린더 및 HoYoLAB 공식 기원 공지 본문·이미지 목록)]
{json.dumps(pickup_candidates, ensure_ascii=False)}

[3. 실시간 수집된 원신 공식 공지·이벤트·뉴스 (고유번호 ref_id 포함)]
{json.dumps(prompt_sources, ensure_ascii=False)}

매우 중요한 작성 규칙:
1. pickup_banners (가장 중요):
   - 위 [2]에서 현재 시각({now_label}) 기준 **지금 진행 중인 캐릭터 이벤트 기원**(1기원, 2기원, 묶음 기원 등)을 공지 본문에 등장한 순서대로 1~3개 선별하세요.
   - **무기 기원('신의 주조', '무기 이벤트 기원', 'Epitome Invocation')은 절대 포함하지 마세요.**
   - 이미 종료된 이전 픽업 기원도 제외하세요.
   - 각 배너 항목에 `chosen_image`를 넣을 때는 위 [2]의 `images` 배열에 실제로 들어 있는 이미지 URL 중 해당 캐릭터(1기원/2기원) 배너에 맞는 URL을 서로 겹치지 않게 선택하세요.
   - `end_iso`: 한국 시각(KST, +09:00) 기준 정확한 기원 종료 시각을 `YYYY-MM-DDTHH:MM:SS+09:00` 형식으로 기재하세요. 확인 불가하면 `""`.
2. redeem_codes: 위 [1]의 리딤코드 보상을 자연스러운 한국어로 번역하세요. 없는 코드는 지어내지 마세요.
3. briefing.items: 위 [3]에서 한국 유저에게 중요한 소식 5~8개를 선별해 2~3줄로 요약하고, 근거 글의 `ref_id`를 정확히 기재하세요.
4. schedules: 위 [3]에 실제 근거 글이 있는 진행 중/예정 일정 4~6개를 정리하고, 근거 글의 `ref_id`를 기재하세요. 근거 없는 일정은 지어내지 마세요.

반드시 마크다운 코드블록 없이 순수 JSON 형식만 출력하세요.
{{
  "pickup_banners": [
    {{
      "ref_id": "H2",
      "phase_label": "캐릭터 이벤트 기원 | 캐릭터 이벤트 기원-2 | 묶음 기원",
      "banner_title": "기원 이름",
      "featured_5star": "5성 픽업 캐릭터 이름 (한국어)",
      "featured_4star": ["4성 캐릭1", "4성 캐릭2", "4성 캐릭3"],
      "period_text": "YYYY-MM-DD ~ YYYY-MM-DD HH:MM KST",
      "end_iso": "YYYY-MM-DDTHH:MM:SS+09:00",
      "summary": "캐릭터 원소·특징 한 줄 소개",
      "chosen_image": "선택한 배너 이미지 URL"
    }}
  ],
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
      "summary": "핵심 내용 한 줄 요약"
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
        "importance": "높음 | 보통"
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

    if parsed is not None:
        raw_banners = parsed.get("pickup_banners")
        final_banners = []
        seen_banner_keys = set()
        used_banner_images = set()

        if isinstance(raw_banners, list):
            for b in raw_banners:
                if not isinstance(b, dict):
                    continue
                phase = clean_text(b.get("phase_label")) or "캐릭터 이벤트 기원"
                btitle = clean_text(b.get("banner_title"))
                star5 = clean_text(b.get("featured_5star"))
                if is_weapon_banner(phase, btitle, star5):
                    continue

                rid = clean_text(b.get("ref_id")).upper()
                meta = ref_map.get(rid) or {}
                post_url = meta.get("url", "")
                end_iso = clean_text(b.get("end_iso")) or meta.get("end_iso", "")
                period_text = clean_text(b.get("period_text")) or meta.get("period_text", "")

                candidate_imgs = []
                ai_img = sanitize_url(b.get("chosen_image"))
                if ai_img:
                    candidate_imgs.append(ai_img)
                for u in (meta.get("images") or []):
                    if u and u not in candidate_imgs:
                        candidate_imgs.append(u)
                if meta.get("image") and meta["image"] not in candidate_imgs:
                    candidate_imgs.append(meta["image"])

                if star5 and wish_posts:
                    for wp in wish_posts:
                        if star5 in wp["title"] or star5 in wp.get("detail_text", ""):
                            if not post_url and wp.get("url"):
                                post_url = wp["url"]
                            for u in (wp.get("images") or []):
                                if u and u not in candidate_imgs:
                                    candidate_imgs.append(u)

                img_url = ""
                for u in candidate_imgs:
                    if u not in used_banner_images:
                        img_url = u
                        break
                if not img_url and candidate_imgs:
                    img_url = candidate_imgs[0]
                if img_url:
                    used_banner_images.add(img_url)

                end_dt = parse_to_kst_dt(end_iso)
                if end_dt and end_dt < now_kst - timedelta(hours=1):
                    continue
                valid_end_iso = end_dt.isoformat() if end_dt else ""

                raw_star4 = b.get("featured_4star")
                star4 = [clean_text(x) for x in raw_star4 if clean_text(x)][:4] if isinstance(raw_star4, list) else []

                dedup_key = (star5 or btitle).lower()
                if not dedup_key or dedup_key in seen_banner_keys:
                    continue
                seen_banner_keys.add(dedup_key)

                final_banners.append({
                    "phase_label": phase,
                    "banner_title": btitle or meta.get("title", "캐릭터 이벤트 기원"),
                    "featured_5star": star5 or btitle or "현재 픽업 캐릭터",
                    "featured_4star": star4,
                    "period_text": period_text,
                    "end_iso": valid_end_iso,
                    "summary": clean_text(b.get("summary")),
                    "image": img_url,
                    "url": post_url
                })

        if not final_banners:
            for cb in calendar_banners[:2]:
                final_banners.append({
                    "phase_label": "캐릭터 이벤트 기원",
                    "banner_title": cb["title"],
                    "featured_5star": cb["characters"][0] if cb["characters"] else cb["title"],
                    "featured_4star": cb["characters"][1:4] if len(cb["characters"]) > 1 else [],
                    "period_text": cb["period_text"],
                    "end_iso": cb["end_iso"],
                    "summary": "현재 진행 중인 캐릭터 픽업 기원",
                    "image": cb["image"],
                    "url": cb["url"]
                })
        if not final_banners:
            for wp in wish_posts[:2]:
                final_banners.append({
                    "phase_label": "캐릭터 이벤트 기원",
                    "banner_title": wp["title"],
                    "featured_5star": wp["title"],
                    "featured_4star": [],
                    "period_text": wp["date_kst"] + " 공지",
                    "end_iso": "",
                    "summary": wp["desc"][:120],
                    "image": wp["image"],
                    "url": wp["url"]
                })

        final_banners = final_banners[:4]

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
                    clean_items.append({
                        "category": clean_text(it.get("category")) or "이슈",
                        "title": title,
                        "summary": clean_text(it.get("summary")),
                        "importance": clean_text(it.get("importance")) or "보통",
                        "url": meta["url"] if meta else "",
                        "source_name": meta["source_name"] if meta else "",
                        "image": meta["image"] if meta else ""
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
                schedules.append({
                    "title": title,
                    "date_kst": clean_text(s.get("date_kst")) or "일시 미정",
                    "category": clean_text(s.get("category")) or "이벤트",
                    "summary": clean_text(s.get("summary")),
                    "url": meta["url"] if meta else "",
                    "source_name": meta["source_name"] if meta else ""
                })
        else:
            schedules = existing.get("schedules", [])

        existing["last_updated_kst"] = now_label
        existing["active_model"] = used_model
        if final_banners:
            existing["pickup_banners"] = final_banners
        existing["redeem_codes"] = merged_codes
        existing["schedules"] = schedules
        existing["briefings"] = briefings

        record_step(
            steps,
            "5. 데이터 저장",
            "OK",
            f"모델: {used_model} / 픽업 배너 {len(final_banners)}개(고유 이미지 {len(used_banner_images)}장), 리딤코드 {len(merged_codes)}개 저장"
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
