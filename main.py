import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

MAX_ARTICLES = 10
OUTPUT_DIR = "output"
JSON_OUTPUT_PATH = os.path.join(OUTPUT_DIR, "weekly_ig_posts.json")
MD_OUTPUT_PATH = os.path.join(OUTPUT_DIR, "weekly_ig_posts.md")

RSS_FEEDS = [
    "https://www.rumah123.com/panduan-properti/feed/",
    "https://news.google.com/rss/search?q=properti+OR+KPR+OR+%22suku+bunga+KPR%22+OR+%22kawasan+hunian%22+when:7d&hl=id&gl=ID&ceid=ID:id",
]

PROPERTY_KEYWORDS = {
    "properti", "kpr", "bi-rate", "bi rate", "suku bunga", "rumah",
    "apartemen", "ppn", "hunian", "takeover", "lrt", "tol", "residensial",
    "developer", "jabodetabek", "shm", "hgb", "kawasan", "lokasi",
    "infrastruktur", "transportasi", "tod", "koridor", "harga", "investasi"
}

SYSTEM_PROMPT = """Anda adalah Senior Social Media Strategist untuk 99 Group Indonesia (Rumah123).
Tugas Anda adalah mengubah daftar artikel berita properti mingguan menjadi TEPAT 3 draf postingan Instagram Carousel siap tayang sesuai jadwal mingguan:
- Post 1 (Senin): Macro Economy & Mortgage Interest Rates (ekonomi makro, suku bunga KPR, tren harga/pasar properti nasional).
- Post 2 (Rabu): Buyer Guide & Financing Strategy (panduan membeli rumah, strategi KPR, legalitas SHM/HGB, pajak, atau skema pembiayaan).
- Post 3 (Jumat): Location Trends & Residential Areas (tren kawasan hunian, akses transportasi, fasilitas umum, atau potensi perkembangan wilayah).

CONTENT QUALITY RULES (WAJIB DIPATUHI):
1. Every post must be strictly based on one of the provided source articles.
2. Never invent facts, statistics, prices, interest rates, legal requirements, property programs, or financial benefits that are not explicitly stated in the source text.
3. Include the exact original source article title, URL, and publication date (`YYYY-MM-DD`) for each post.
4. You MUST always generate all 3 posts (Senin, Rabu, Jumat). Pick the 3 best-matching articles from the 10 provided sources and frame each post around its assigned pillar using only facts present in that article—never omit a post.
5. Keep the content informative, engaging, and easy to understand for Indonesian audiences.
6. Ensure each post aligns with its assigned weekly content pillar without making unsupported claims.
7. Avoid repeating the same information across slides; each slide must advance the explanation.
8. Each slide must provide concrete, useful information rather than vague general statements.
9. Include a clear, practical takeaway for the audience on Slide 4 and in the caption.
10. Use a professional, educational, and approachable brand tone with natural Indonesian property terms (KPR, BI-Rate, SHM, HGB, ready stock, PPN DTP).

FORMAT OUTPUT JSON WAJIB:
Kembalikan HANYA objek JSON valid dengan key utama "posts" berisi array TEPAT 3 objek, masing-masing memiliki struktur persis berikut:
{
    "posts": [
    {
        "hari_tayang": "Senin | Rabu | Jumat",
        "pilar_konten": "Nama pilar konten sesuai hari",
        "sumber_berita": {
            "judul": "Judul persis dari daftar artikel sumber",
            "url": "URL persis dari daftar artikel sumber",
            "tanggal_publikasi": "YYYY-MM-DD"
        },
        "judul_hook": "Judul utama cover slide 1 (maksimal 12 kata)",
        "slides": [
            { "slide_ke": 1, "headline": "Judul Slide 1", "isi": "Isi ringkas & hook pembuka" },
            { "slide_ke": 2, "headline": "Judul Slide 2", "isi": "Fakta/konteks utama dari sumber berita" },
            { "slide_ke": 3, "headline": "Judul Slide 3", "isi": "Penjelasan detail/dampak bagi pembeli" },
            { "slide_ke": 4, "headline": "Judul Slide 4", "isi": "Langkah praktis (takeaway) & CTA" }
        ],
        "caption": "Caption Instagram edukatif dalam Bahasa Indonesia dengan CTA dan pertanyaan interaksi",
        "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4", "#Tag5", "#Tag6", "#Tag7", "#Tag8"],
        "prompt_desain_cover": "Arahan visual editorial untuk desainer grafis (rasio 4:5, warna navy #0F2942 & oranye #F26522)"
        }
    ]
}"""


def clean_html(raw_text: str) -> str:
    no_tags = re.sub(r"<[^>]*?>", " ", raw_text or "")
    return re.sub(r"\s+", " ", no_tags).strip()


def normalize_pub_date(raw_date: str) -> str:
    if not raw_date:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt.strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_current_week_id() -> str:
    now = datetime.now(timezone.utc)
    iso_year, iso_week, _ = now.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def compute_digest_hash(articles: list[dict]) -> str:
    serialized = json.dumps(
        [{"title": a["title"], "link": a["link"]} for a in articles],
        sort_keys=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def load_existing_cache(week_id: str, digest_hash: str) -> dict | None:
    if not os.path.exists(JSON_OUTPUT_PATH):
        return None
    try:
        with open(JSON_OUTPUT_PATH, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if (
            cached.get("week_id") == week_id
            and cached.get("digest_hash") == digest_hash
            and isinstance(cached.get("posts"), list)
            and len(cached["posts"]) == 3
        ):
            return cached
    except (OSError, json.JSONDecodeError):
        return None
    return None


def _parse_single_feed(feed_url: str, seen_titles: set[str]) -> list[dict]:
    items_found = []
    content_ns = "{http://purl.org/rss/1.0/modules/content/}encoded"

    try:
        req = urllib.request.Request(
            feed_url,
            headers={"User-Agent": "99Group-Weekly-IG-Bot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as response:
            xml_content = response.read()

        root = ET.fromstring(xml_content)
        for item in root.findall(".//item"):
            raw_title = (item.findtext("title") or "").strip()
            title = re.sub(r"\s+-\s+[^-]+$", "", raw_title).strip()
            link = (item.findtext("link") or "").strip()
            pub_date = normalize_pub_date((item.findtext("pubDate") or "").strip())

            full_or_desc = item.findtext(content_ns) or item.findtext("description") or ""
            snippet = clean_html(full_or_desc)[:550]

            normalized = title.lower()
            if not title or not link or normalized in seen_titles:
                continue

            searchable = f"{normalized} {snippet.lower()}"
            if not any(kw in searchable for kw in PROPERTY_KEYWORDS):
                continue

            seen_titles.add(normalized)
            items_found.append({
                "title": title,
                "link": link,
                "pub_date": pub_date,
                "snippet": snippet,
            })
    except Exception as exc:
        print(f"[WARN] Gagal membaca RSS ({feed_url}): {exc}")

    return items_found


def fetch_weekly_property_news(max_articles: int = MAX_ARTICLES) -> list[dict]:
    seen_titles: set[str] = set()
    feed_buckets = [_parse_single_feed(url, seen_titles) for url in RSS_FEEDS]

    # Ambil secara bergantian (round-robin) agar seluruh sumber RSS terwakili seimbang
    balanced: list[dict] = []
    idx = 0
    while len(balanced) < max_articles:
        added_in_round = False
        for bucket in feed_buckets:
            if idx < len(bucket) and len(balanced) < max_articles:
                balanced.append(bucket[idx])
                added_in_round = True
        if not added_in_round:
            break
        idx += 1

    return balanced


def validate_and_ground_posts(posts: list[dict], articles: list[dict]) -> list[dict]:
    if not isinstance(posts, list) or len(posts) != 3:
        raise ValueError(
            f"Jumlah postingan harus tepat 3, diterima: {len(posts) if isinstance(posts, list) else 0}"
        )

    by_url = {a["link"].strip(): a for a in articles}
    by_title = {a["title"].strip().lower(): a for a in articles}

    for idx, post in enumerate(posts, start=1):
        slides = post.get("slides")
        if not isinstance(slides, list) or len(slides) != 4:
            raise ValueError(f"Post {idx} harus memiliki tepat 4 slide.")

        src = post.get("sumber_berita")
        if not isinstance(src, dict):
            raise ValueError(f"Post {idx} memiliki format 'sumber_berita' yang tidak valid (harus objek).")

        raw_url = (src.get("url") or "").strip()
        raw_title = (src.get("judul") or "").strip().lower()

        matched_article = by_url.get(raw_url) or by_title.get(raw_title)
        if not matched_article:
            raise ValueError(
                f"Post {idx} merujuk pada sumber yang tidak ada di daftar artikel RSS: '{src.get('judul')}' ({raw_url})"
            )

        post["sumber_berita"] = {
            "judul": matched_article["title"],
            "url": matched_article["link"],
            "tanggal_publikasi": matched_article["pub_date"],
        }

    return posts


def generate_three_posts_single_request(articles: list[dict], api_key: str) -> list[dict]:
    digest_lines = [
        (
            f"[Artikel {idx + 1}]\n"
            f"Judul: {art['title']}\n"
            f"URL: {art['link']}\n"
            f"Tanggal Publikasi: {art['pub_date']}\n"
            f"Isi/Ringkasan: {art['snippet']}"
        )
        for idx, art in enumerate(articles)
    ]
    digest_text = "\n\n---\n\n".join(digest_lines)

    base_user_prompt = (
        f"Berikut adalah {len(articles)} artikel berita properti terverifikasi minggu ini. "
        f"Pilih 3 artikel yang paling sesuai untuk masing-masing pilar (Post 1 Senin, Post 2 Rabu, Post 3 Jumat) "
        f"dan hasilkan TEPAT 3 objek postingan dalam array 'posts' sesuai aturan kualitas konten:\n\n{digest_text}"
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": base_user_prompt},
    ]

    max_attempts = 2
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        payload = {
            "model": "openai/gpt-oss-120b",
            "temperature": 0.2,
            "max_tokens": 4096,
            "response_format": {"type": "json_object"},
            "messages": messages,
        }

        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "99Group-Weekly-IG-Bot/1.0",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                raw_body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"Groq API HTTP {err.code}: {detail}") from err

        content_text = raw_body["choices"][0]["message"]["content"]
        try:
            parsed = json.loads(content_text)
            raw_posts = parsed.get("posts", [])
            return validate_and_ground_posts(raw_posts, articles)
        except (json.JSONDecodeError, ValueError) as val_err:
            last_error = val_err
            if attempt < max_attempts:
                print(f"   [RETRY] Percobaan {attempt} belum sesuai skema ({val_err}). Mengulang 1x...")
                messages.append({"role": "assistant", "content": content_text})
                messages.append({
                    "role": "user",
                    "content": (
                        f"Validasi gagal: {val_err}. Perbaiki respons Anda agar mengembalikan JSON valid "
                        "dengan array 'posts' berisi TEPAT 3 objek (Senin, Rabu, Jumat), masing-masing 4 slide, "
                        "dan 'sumber_berita' yang merujuk persis ke judul dan URL dari daftar artikel di atas."
                    ),
                })
                time.sleep(2)

    raise RuntimeError(f"Gagal menghasilkan output tervalidasi setelah {max_attempts} percobaan: {last_error}")


def render_markdown(posts: list[dict], week_id: str, generated_at: str) -> str:
    lines = [
        "# Weekly Instagram Content Drafts — 99 Group / Rumah123",
        f"- **Periode Minggu:** `{week_id}`",
        f"- **Waktu Generate:** `{generated_at}`\n",
    ]

    for idx, post in enumerate(posts, start=1):
        sumber = post.get("sumber_berita", {})
        lines.append(f"## POST {idx}: {post.get('hari_tayang', '')} — {post.get('pilar_konten', '')}")
        lines.append(f"- **Judul Sumber:** {sumber.get('judul', '')}")
        lines.append(f"- **URL Sumber:** {sumber.get('url', '')}")
        lines.append(f"- **Tanggal Publikasi:** `{sumber.get('tanggal_publikasi', '')}`")
        lines.append(f"- **Hook Cover:** {post.get('judul_hook', '')}\n")

        for slide in post.get("slides", []):
            lines.append(f"### Slide {slide.get('slide_ke')} — {slide.get('headline')}")
            lines.append(f"{slide.get('isi')}\n")

        lines.append("### Caption Instagram")
        lines.append(f"{post.get('caption', '')}\n")
        lines.append(" ".join(post.get("hashtags", [])))
        lines.append("\n### Brief Desain Cover")
        lines.append(f"> {post.get('prompt_desain_cover', '')}\n")
        lines.append("---\n")

    return "\n".join(lines)


def main() -> None:
    force_regenerate = "--force" in sys.argv
    week_id = get_current_week_id()

    print(f"1. Mengambil maksimal {MAX_ARTICLES} artikel berita properti seimbang dari RSS...")
    articles = fetch_weekly_property_news(max_articles=MAX_ARTICLES)
    print(f"   Ditemukan {len(articles)} artikel unik.")

    if not articles:
        print("Tidak ada artikel relevan yang ditemukan.")
        return

    digest_hash = compute_digest_hash(articles)

    if not force_regenerate:
        cached = load_existing_cache(week_id, digest_hash)
        if cached is not None:
            print(
                f"2. Hasil untuk periode {week_id} sudah tersimpan di '{JSON_OUTPUT_PATH}'. "
                "Permintaan ke Groq dilewati (gunakan '--force' untuk membuat ulang)."
            )
            return

    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "Environment variable GROQ_API_KEY belum diatur. "
            "Atur terlebih dahulu dengan: $env:GROQ_API_KEY='gsk_...'"
        )

    print(f"2. Mengirim {len(articles)} artikel dalam 1 permintaan ke Groq dan memvalidasi output...")
    posts = generate_three_posts_single_request(articles, api_key)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    saved_payload = {
        "week_id": week_id,
        "digest_hash": digest_hash,
        "generated_at": generated_at,
        "article_count": len(articles),
        "posts": posts,
    }

    with open(JSON_OUTPUT_PATH, "w", encoding="utf-8") as f_json:
        json.dump(saved_payload, f_json, ensure_ascii=False, indent=2)

    with open(MD_OUTPUT_PATH, "w", encoding="utf-8") as f_md:
        f_md.write(render_markdown(posts, week_id, generated_at))

    print(f"3. Selesai! {len(posts)} postingan tervalidasi tersimpan di '{MD_OUTPUT_PATH}' dan '{JSON_OUTPUT_PATH}'.")

if __name__ == "__main__":
    main()