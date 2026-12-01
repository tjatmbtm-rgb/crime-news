#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
crime-news 自動更新スクリプト

複数のニュースRSSを取得し、事件・事故・火災・詐欺などに関連する記事だけを
見出し＋出典＋時刻＋リンクの形で最大30件にまとめ、既存の index.html の
データ部分（window.__DATA__）を差し替えて再生成する。あわせて
sitemap.xml の lastmod を更新する。

- Python標準ライブラリのみで動作（pip install 不要）
- 記事本文は転載しない（見出しとリンクのみ。NHKのRSSに含まれる
  配信元自身のリード文がある場合のみ要約欄に利用する）
- フィード取得に失敗しても全体は止めない
- 取得できた関連記事が0件なら index.html は上書きしない
- 前回と記事セットが同じならファイルを変更しない（無駄なコミット防止）

配置: リポジトリのルート（index.html と同じ場所）に置く。
実行: python3 update_news.py
"""

import json
import re
import sys
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape

JST = timezone(timedelta(hours=9))
SITE_URL = "https://tjatmbtm-rgb.github.io/crime-news/"
MAX_ARTICLES = 30
USER_AGENT = "crime-news-updater/1.0 (+https://tjatmbtm-rgb.github.io/crime-news/)"
FETCH_TIMEOUT = 20  # seconds

# ---------------------------------------------------------------------------
# 取得元RSS（いずれも公開RSSフィード）
# ---------------------------------------------------------------------------
FEEDS = [
    # NHK 主要ニュース
    ("NHKニュース", "https://www3.nhk.or.jp/rss/news/cat0.xml"),
    # NHK 社会
    ("NHKニュース", "https://www3.nhk.or.jp/rss/news/cat1.xml"),
    # Yahoo!ニュース トピックス（国内）
    ("Yahoo!ニュース", "https://news.yahoo.co.jp/rss/topics/domestic.xml"),
    # Google News 検索: 事件 事故 火災 詐欺
    (None, "https://news.google.com/rss/search?q=%E4%BA%8B%E4%BB%B6%20%E4%BA%8B%E6%95%85%20%E7%81%AB%E7%81%BD%20%E8%A9%90%E6%AC%BA&hl=ja&gl=JP&ceid=JP:ja"),
    # Google News 検索: 逮捕 殺人 強盗 詐欺
    (None, "https://news.google.com/rss/search?q=%E9%80%AE%E6%8D%95%20%E6%AE%BA%E4%BA%BA%20%E5%BC%B7%E7%9B%97%20%E8%A9%90%E6%AC%BA&hl=ja&gl=JP&ceid=JP:ja"),
]

# ---------------------------------------------------------------------------
# カテゴリ判定（上から順に優先して判定）
# ---------------------------------------------------------------------------
CATEGORY_RULES = [
    ("詐欺・サイバー", [
        "詐欺", "詐取", "だまし取", "騙し取", "特殊詐欺", "オレオレ", "還付金詐欺",
        "投資詐欺", "ロマンス詐欺", "フィッシング", "サイバー", "不正アクセス",
        "ランサムウェア", "収賄", "贈賄", "横領", "着服", "闇バイト",
        "ニセ警察", "偽警察", "警察官かたる", "警察官をかたる", "振り込め",
    ]),
    ("火災・労災", [
        "火災", "出火", "火事", "延焼", "全焼", "半焼", "放火", "焼死",
        "労災", "労働災害", "感電", "爆発事故", "ガス漏れ",
    ]),
    ("交通事故", [
        "交通事故", "衝突事故", "追突", "はねられ", "はねる", "ひき逃げ",
        "当て逃げ", "横転", "飲酒運転", "無免許運転", "逆走", "玉突き",
        "車両事故", "踏切事故", "多重事故", "バイク事故", "転落事故",
    ]),
    ("裁判・捜査", [
        "裁判", "判決", "起訴", "懲役", "求刑", "公判", "地裁", "高裁",
        "最高裁", "書類送検", "送検", "略式命令", "科料", "実刑", "執行猶予",
        "無罪判決", "有罪判決", "被告", "再逮捕",  # 再逮捕は事件性も高いが捜査側の動きとして扱う
    ]),
    ("事件・犯罪", [
        "殺人", "殺害", "逮捕", "容疑", "強盗", "窃盗", "万引き", "傷害事件",
        "暴行", "遺体", "死体", "行方不明", "誘拐", "監禁", "盗撮", "痴漢",
        "わいせつ", "刺され", "刺し", "切りつけ", "銃撃", "発砲", "不審火",
        "事件", "捜査", "指名手配", "逃走中", "立てこもり", "脅迫容疑",
        "詐欺容疑", "窃盗容疑", "殺人容疑",
    ]),
]

# 関連キーワードのいずれにも当たらない記事は除外される。
# ノイズ除外（スポーツ・芸能などの文脈でキーワードに当たるもの）
EXCLUDE_WORDS = [
    "高校野球", "プロ野球", "サッカー", "五輪", "オリンピック",
    "容疑者X",  # 作品名などの誤検出防止の例
]

# 都道府県 → 地域（サイト既存の地域区分に合わせる。北陸・甲信越は区分がないため「全国・不明」）
PREF_AREA = {}
for _p in ["北海道", "青森", "岩手", "宮城", "秋田", "山形", "福島"]:
    PREF_AREA[_p] = "北海道・東北"
for _p in ["茨城", "栃木", "群馬", "埼玉", "千葉", "東京", "神奈川"]:
    PREF_AREA[_p] = "関東"
for _p in ["愛知", "岐阜", "三重", "静岡"]:
    PREF_AREA[_p] = "東海"
for _p in ["滋賀", "京都", "大阪", "兵庫", "奈良", "和歌山"]:
    PREF_AREA[_p] = "関西"
for _p in ["鳥取", "島根", "岡山", "広島", "山口", "徳島", "香川", "愛媛", "高知"]:
    PREF_AREA[_p] = "中国・四国"
for _p in ["福岡", "佐賀", "長崎", "熊本", "大分", "宮崎", "鹿児島", "沖縄"]:
    PREF_AREA[_p] = "九州・沖縄"
# 市区のヒント（area_hint 用）
CITY_HINTS = [
    "札幌", "仙台", "名古屋", "横浜", "川崎", "さいたま", "千葉", "神戸",
    "広島", "北九州", "新潟", "浜松", "堺", "岡山", "相模原", "船橋",
]


def log(msg):
    print(msg, flush=True)


def fetch_feed(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as res:
        return res.read()


def parse_pubdate(text):
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text.strip())
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(JST)


def clean_text(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", "", text)  # タグ除去
    return unescape(text).strip()


def classify(title):
    for word in EXCLUDE_WORDS:
        if word in title:
            return None
    for category, keywords in CATEGORY_RULES:
        for kw in keywords:
            if kw in title:
                return category
    return None


def detect_area(title):
    for pref, area in PREF_AREA.items():
        if pref in title:
            return area, pref
    for city in CITY_HINTS:
        if city in title:
            # 政令市は所属地域を推定
            region = {
                "札幌": "北海道・東北", "仙台": "北海道・東北",
                "名古屋": "東海", "浜松": "東海",
                "横浜": "関東", "川崎": "関東", "さいたま": "関東",
                "千葉": "関東", "相模原": "関東", "船橋": "関東",
                "神戸": "関西", "堺": "関西",
                "広島": "中国・四国", "岡山": "中国・四国",
                "北九州": "九州・沖縄", "新潟": "全国・不明",
            }[city]
            return region, city
    return "全国・不明", ""


def collect_articles():
    """全フィードから関連記事を集め、重複排除して新しい順に返す。"""
    by_url = {}
    for default_source, url in FEEDS:
        try:
            raw = fetch_feed(url)
            root = ET.fromstring(raw)
        except Exception as e:  # フィード単位で失敗を握って続行
            log(f"[warn] フィード取得失敗: {url} ({e})")
            continue
        channel = root.find("channel")
        if channel is None:
            log(f"[warn] channel が見つからない: {url}")
            continue
        items = channel.findall("item")
        kept = 0
        for item in items:
            title = clean_text(item.findtext("title"))
            link = (item.findtext("link") or "").strip()
            if not title or not link:
                continue
            published = parse_pubdate(item.findtext("pubDate"))
            if published is None:
                continue
            # 出典
            source = default_source
            src_el = item.find("source")
            if src_el is not None and src_el.text:
                source = src_el.text.strip()
            # Google News はタイトル末尾に「 - 媒体名」が付くので取り除く
            if source and title.endswith(" - " + source):
                title = title[: -(len(source) + 3)].strip()
            if not source:
                source = "ニュース配信元"
            category = classify(title)
            if category is None:
                continue
            # 要約: 配信元RSS自身のリード文のみ利用（HTML断片のものは使わない）
            summary = ""
            desc = item.findtext("description")
            if desc and "<" not in desc:
                summary = clean_text(desc)
                if len(summary) > 220:
                    summary = summary[:220].rstrip() + "…"
            area, area_hint = detect_area(title)
            article = {
                "title": title,
                "category": category,
                "area": area,
                "area_hint": area_hint,
                "source": source,
                "url": link,
                "published": published.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
                "summary": summary,
                "has_body": bool(summary),
                "_dt": published,
            }
            # 重複排除（リンクURL基準。新しい方を残す）
            old = by_url.get(link)
            if old is None or published > old["_dt"]:
                by_url[link] = article
                kept += 1
        log(f"[ok] {url[:60]}... items={len(items)} 関連={kept}")
    articles = list(by_url.values())
    # 同一見出しの重複（配信元違い）も除く
    seen_titles = set()
    unique = []
    for a in sorted(articles, key=lambda x: x["_dt"], reverse=True):
        key = re.sub(r"[\s　]", "", a["title"])
        if key in seen_titles:
            continue
        seen_titles.add(key)
        unique.append(a)
    # 新しい記事が十分あるときは、31日より古い記事は載せない
    now = datetime.now(JST)
    fresh = [a for a in unique if now - a["_dt"] <= timedelta(days=31)]
    if len(fresh) >= MAX_ARTICLES:
        unique = fresh
    return unique[:MAX_ARTICLES]


def load_existing_data(html_text):
    m = re.search(r"window\.__DATA__\s*=\s*(\{.*?\});</script>", html_text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def same_article_set(old_data, new_articles):
    if not old_data:
        return False
    old = [(a.get("title"), a.get("url")) for a in old_data.get("articles", [])]
    new = [(a["title"], a["url"]) for a in new_articles]
    return old == new


def build_index_html(template_html, data, now):
    """既存 index.html をテンプレートとして、データと表示文言を差し替える。"""
    html_text = template_html
    data_json = json.dumps(data, ensure_ascii=False)
    html_text, n = re.subn(
        r"window\.__DATA__\s*=\s*\{.*?\};</script>",
        "window.__DATA__ = " + data_json + ";</script>",
        html_text, count=1, flags=re.S,
    )
    if n == 0:
        raise RuntimeError("index.html 内に window.__DATA__ が見つかりません")
    # サブバーの初期表示
    updated_label = f"{now.month}/{now.day} {now.hour:02d}:{now.minute:02d} 更新 ・ 全{data['count']}件"
    html_text = re.sub(
        r'(<span id="subinfo"[^>]*>).*?(</span>)',
        r"\g<1>" + updated_label + r"\g<2>",
        html_text, count=1,
    )
    # フッター: 出典一覧
    sources = []
    for a in data["articles"]:
        if a["source"] not in sources:
            sources.append(a["source"])
    html_text = re.sub(
        r"(<p><b>出典</b>：).*?(</p>)",
        r"\g<1>" + "・".join(sources) + r"\g<2>",
        html_text, count=1,
    )
    # フッター: 最終更新行（要約の出所表記も実態に合わせる）
    footer_line = (
        f"最終更新：{now.year}年{now.month}月{now.day}日 "
        f"{now.hour:02d}:{now.minute:02d}（JST）／見出しは各配信元のRSSに基づきます。"
    )
    html_text = re.sub(
        r"<p>最終更新：.*?</p>",
        "<p>" + footer_line + "</p>",
        html_text, count=1,
    )
    # フッター冒頭の説明文（要約掲載の表記を実態に合わせる）
    html_text = html_text.replace(
        "見出しと要約を掲載しています",
        "見出しと出典を掲載しています",
    )
    # 詳細シート: 要約ラベルの表記
    html_text = html_text.replace(
        "要約（配信元記事の本文冒頭より）",
        "概要（配信元RSSのリード文より）",
    )
    # 詳細シート: 要約がない記事では案内文を表示する
    html_text = html_text.replace(
        '$("#sheet-summary").textContent = a.summary;',
        '$("#sheet-summary").textContent = a.summary || '
        '"この記事は見出しのみの掲載です。全文は「情報元へリンク」からご確認ください。";',
    )
    return html_text


def build_sitemap(now):
    lastmod = now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        f"    <loc>{SITE_URL}</loc>\n"
        f"    <lastmod>{lastmod}</lastmod>\n"
        "    <changefreq>hourly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>\n"
        "</urlset>\n"
    )


def main():
    base_dir = sys.path[0] or "."
    index_path = f"{base_dir}/index.html"
    sitemap_path = f"{base_dir}/sitemap.xml"

    try:
        with open(index_path, encoding="utf-8") as f:
            template_html = f.read()
    except OSError as e:
        log(f"[error] index.html が読めません: {e}")
        return 1

    articles = collect_articles()
    log(f"関連記事: {len(articles)} 件")
    if not articles:
        log("[abort] 取得できた関連記事が0件のため、index.html は上書きしません")
        return 0

    old_data = load_existing_data(template_html)
    public_articles = [
        {k: v for k, v in a.items() if not k.startswith("_")} for a in articles
    ]
    if same_article_set(old_data, public_articles):
        log("[skip] 前回と同じ記事セットのため、ファイルは変更しません")
        return 0

    now = datetime.now(JST)
    data = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "window_hours": 54,
        "count": len(public_articles),
        "articles": public_articles,
    }
    new_html = build_index_html(template_html, data, now)
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(new_html)
    with open(sitemap_path, "w", encoding="utf-8") as f:
        f.write(build_sitemap(now))
    log(f"[done] index.html / sitemap.xml を更新（{data['count']}件, {data['generated_at']}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
