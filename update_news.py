#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
crime-news 自動更新スクリプト

複数のニュースRSSを取得し、事件・事故・火災・詐欺などに関連する記事だけを
見出し＋出典＋時刻＋リンクの形で最大30件にまとめ、既存の index.html の
データ部分（window.__DATA__）を差し替えて再生成する。あわせて
sitemap.xml の lastmod を更新する。

- Python標準ライブラリのみで動作（pip install 不要）
- 記事本文は転載しない（見出しとリンクのみ。配信元RSSに含まれる
  リード文がある場合のみ要約欄に利用する）
- 掲載対象は直近 WINDOW_HOURS 時間の記事だけ（古い記事を「速報」として出さない）
- 同一事件の重複（配信元違い）は見出しの類似と地点で判定して除く
- カテゴリ・地域・配信元ごとの上限で偏りを防ぐ
- フィード取得に失敗しても全体は止めない
- 取得できた関連記事が0件なら index.html は上書きしない
- 前回と記事セットが同じならファイルを変更しない（無駄なコミット防止）

配置: リポジトリのルート（index.html と同じ場所）に置く。
実行: python3 update_news.py
"""

import html
import json
import re
import sys
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

JST = timezone(timedelta(hours=9))
SITE_URL = "https://tjatmbtm-rgb.github.io/crime-news/"
MAX_ARTICLES = 30
WINDOW_HOURS = 54          # 何時間前までの記事を対象にするか
MIN_ARTICLES = 12          # これ未満なら上限を緩めて補充する
USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
FETCH_TIMEOUT = 25  # seconds


def gn(query):
    """Google News 検索RSS（when: で期間を限定）。"""
    return (
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote(query, safe="")
        + "&hl=ja&gl=JP&ceid=JP:ja"
    )


# ---------------------------------------------------------------------------
# 取得元RSS（いずれも公開RSSフィード）
# 種別: nhk / yahoo / gnews
# ---------------------------------------------------------------------------
FEEDS = [
    # NHK 社会（現在のRSS配信元。旧 www3.nhk.or.jp/rss は2026年8月で更新停止）
    ("NHKニュース", "https://news.web.nhk/n-data/conf/na/rss/cat1.xml", "nhk"),
    # NHK 主要ニュース
    ("NHKニュース", "https://news.web.nhk/n-data/conf/na/rss/cat0.xml", "nhk"),
    # Yahoo!ニュース トピックス（国内）
    ("Yahoo!ニュース", "https://news.yahoo.co.jp/rss/topics/domestic.xml", "yahoo"),
    # 地域局の配信（Yahoo!ニュース経由・リード文あり）
    ("CBCテレビ", "https://news.yahoo.co.jp/rss/media/cbc/all.xml", "yahoo"),
    ("関西テレビ", "https://news.yahoo.co.jp/rss/media/kantele/all.xml", "yahoo"),
    ("福島中央テレビ", "https://news.yahoo.co.jp/rss/media/fct/all.xml", "yahoo"),
    ("熊本県民テレビ", "https://news.yahoo.co.jp/rss/media/kkt/all.xml", "yahoo"),
    # Google News 検索（直近2日 = 54時間をカバー）
    (None, gn("事件 when:2d"), "gnews"),
    (None, gn("事故 when:2d"), "gnews"),
    (None, gn("交通事故 when:2d"), "gnews"),
    (None, gn("火災 when:2d"), "gnews"),
    (None, gn("詐欺 when:2d"), "gnews"),
    (None, gn("逮捕 when:2d"), "gnews"),
    (None, gn("強盗 when:2d"), "gnews"),
    (None, gn("判決 when:2d"), "gnews"),
]

# ---------------------------------------------------------------------------
# カテゴリ判定（見出しを優先。上から順に判定）
# ---------------------------------------------------------------------------
CATEGORY_RULES = [
    ("詐欺・サイバー", [
        "詐欺", "詐取", "だまし取", "騙し取", "特殊詐欺", "オレオレ", "還付金詐欺",
        "投資詐欺", "ロマンス詐欺", "フィッシング", "不正アクセス", "サイバー",
        "ランサムウェア", "収賄", "贈賄", "横領", "着服", "不正受給",
        "ニセ警察", "偽警察", "警察官かたる", "警察官をかたる", "振り込め", "架空の工事",
    ]),
    ("裁判・捜査", [
        "裁判", "判決", "起訴", "懲役", "求刑", "公判", "地裁", "高裁",
        "最高裁", "書類送検", "送検", "略式命令", "実刑", "執行猶予",
        "無罪判決", "有罪判決", "被告", "再逮捕", "不起訴",
    ]),
    ("火災・労災", [
        "火災", "出火", "火事", "延焼", "全焼", "半焼", "放火", "焼死", "焼け跡",
        "労災", "労働災害", "感電", "爆発", "ガス漏れ", "死亡災害",
    ]),
    ("交通事故", [
        "交通事故", "衝突事故", "追突", "はねられ", "はねる", "ひき逃げ",
        "当て逃げ", "横転", "飲酒運転", "無免許運転", "逆走", "玉突き",
        "車両事故", "踏切事故", "多重事故", "バイク事故", "転落事故",
        "危険運転", "車が暴走", "道路横断",
    ]),
    ("事件・犯罪", [
        "殺人", "殺害", "逮捕", "容疑", "強盗", "窃盗", "万引き", "傷害",
        "暴行", "遺体", "死体", "行方不明", "誘拐", "監禁", "盗撮", "痴漢",
        "わいせつ", "刺され", "刺し", "切りつけ", "銃撃", "発砲", "不審火",
        "事件", "捜査", "指名手配", "逃走中", "立てこもり", "脅迫",
        "詐欺容疑", "窃盗容疑", "殺人容疑", "ひったくり", "空き巣", "闇バイト",
        "覚醒剤", "大麻", "薬物", "ストーカー", "虐待", "性的",
    ]),
]

# 事件性のない記事（啓発・催し・経済・芸能など）を除外
# 必ず除外（意見・解説・会社発表・統計）
HARD_EXCLUDE_WORDS = [
    "コラム", "社説", "オピニオン", "解説", "識者", "今こそ知りたい",
    "支持します", "私見", "写真特集", "統計", "交通事故死者",
    "適時開示", "に関するお知らせ", "発生状況", "覚書", "実証実験",
    "セミナー", "講習会", "講演", "ランキング", "占い",
    # 公的機関・交通情報のお知らせ
    "お知らせ", "ダッシュボード", "概況", "実況再見", "通行止めのお知らせ",
]
# 逮捕・判決などの報道の結論がない場合に除外（催し・啓発・注意喚起）
EXCLUDE_WORDS = [
    "一日警察署長", "県民運動", "啓発", "呼びかけ", "呼び掛け", "防止大使",
    "出動式", "総合訓練", "防犯イベント", "標語", "コンテスト", "写真記者協会",
    "優勝", "決勝", "選手", "投手", "試合", "リーグ戦", "大会", "大賞",
    "選挙", "立候補", "衆院", "参院", "国会", "予算", "株価", "為替", "決算",
    "業績", "新商品", "発売", "セール", "オープン", "開幕", "イルミネ",
    "クリスマス", "初詣", "年賀", "天気", "気温", "紅葉", "桜", "津波",
    "震度", "台風", "鳥インフル", "猛暑", "熱中症", "破産", "倒産",
    "投資ファンド", "買収", "値上げ", "ガソリン", "番組", "アナウンサー",
    "映画", "ドラマ", "ライブ", "交通情報", "取締情報", "ネーミング",
    "寄贈", "贈る", "認知度", "イチョウ", "イノシシ", "観光", "展示",
    "開館", "記念式典", "講演", "刺身", "漁が解禁", "初競り", "水揚げ",
    # 速報サイトに不要な番組・配信記事
    "TVer", "あらすじ", "ネタバレ", "主題歌", "主演", "舞台挨拶", "声優",
    "配信開始", "アニメ", "漫画", "小説",
    # 催し・注意喚起・特集の言い回し
    "防止", "特集", "締結", "注意を呼び", "防ごう", "対策アプリ",
    "記憶", "心痛", "合唱",
    # 芸能・輸送情報
    "現状報告", "所属事務所", "公式サイト", "ダイヤ乱れ", "運休", "運行見合せ",
    "同調", "芸人", "タレント", "アイドル",
    # 街・建物の話題
    "解体", "跡地", "建て替え", "再開発", "竣工",
    # 生活情報・解説
    "事故率", "目安", "活用を希望", "予報", "体操",
]

# 事件・事故として報じられる記事に必ず現れる語（これがない記事は広報・解説とみなす）
EVENT_WORDS = [
    "逮捕", "容疑", "判決", "求刑", "起訴", "送検", "死亡", "重体", "重傷",
    "軽傷", "けが", "被害", "火災", "事故", "遺体", "逃走", "侵入",
    "強盗", "殺人", "放火", "詐取", "だまし取", "騙し取", "出火", "全焼",
    "半焼", "追突", "はねられ", "ひき逃げ", "転落", "発砲", "銃撃",
    "切りつけ", "刺され", "暴行", "傷害", "わいせつ", "監禁", "誘拐",
    "行方不明", "覚醒剤", "大麻", "薬物", "痴漢", "盗撮", "ひったくり",
    "空き巣", "万引き", "不正アクセス", "漏えい", "流出", "ひき逃げ",
    "危険運転", "炎上", "衝突", "横転", "逆走",
]
EXCLUDE_REGEX = [r"から\d+年", r"\d+周年", r"計\d+件", r"\d+件\d+人に"]

# 海外メディア・プレスリリース配信（国内の事件・事故記事ではないもの）
BLOCKED_SOURCE_TOKENS = (
    "vietnam", "afpbb", "record china", "レコードチャイナ", "サーチナ",
    "中央日報", "朝鮮日報", "조선일보", "chosun", "중앙일보", "동아일보",
    "한겨레", "연합뉴스", "매일경제", "한국일보", "聯合ニュース", "新華社",
    "人民網", "prtimes", "mbp-japan", "atpress", "valuepress", "dreamnews",
    "prwire",
)

# 国内の場所が出てこない海外の事件（国内の事件・事故ではない）
FOREIGN_WORDS = [
    "韓国", "北朝鮮", "中国", "台湾", "香港", "アメリカ", "カナダ", "メキシコ",
    "ブラジル", "アルゼンチン", "スペイン", "イタリア", "フランス", "ドイツ",
    "イギリス", "ロシア", "インド", "フィリピン", "タイ", "ベトナム",
    "インドネシア", "マレーシア", "シンガポール", "オーストラリア",
    "ニュージーランド", "南アフリカ", "トルコ", "イスラエル", "ウクライナ",
    "ヨーロッパ", "欧州", "アフリカ", "現地報道", "海外で",
]

# 報道の結論を示す語（これがある記事は啓発・イベント記事でも掲載する）
LEGAL_WORDS = ["逮捕", "容疑", "判決", "求刑", "起訴", "送検", "不起訴"]

# 都道府県 → 地域
PREF_REGION = {}
for _p in ["北海道", "青森", "岩手", "宮城", "秋田", "山形", "福島"]:
    PREF_REGION[_p] = "北海道・東北"
for _p in ["茨城", "栃木", "群馬", "埼玉", "千葉", "東京", "神奈川"]:
    PREF_REGION[_p] = "関東"
for _p in ["新潟", "富山", "石川", "福井", "山梨", "長野", "岐阜", "静岡", "愛知", "三重"]:
    PREF_REGION[_p] = "中部・北陸"
for _p in ["滋賀", "京都", "大阪", "兵庫", "奈良", "和歌山"]:
    PREF_REGION[_p] = "関西"
for _p in ["鳥取", "島根", "岡山", "広島", "山口", "徳島", "香川", "愛媛", "高知"]:
    PREF_REGION[_p] = "中国・四国"
for _p in ["福岡", "佐賀", "長崎", "熊本", "大分", "宮崎", "鹿児島", "沖縄"]:
    PREF_REGION[_p] = "九州・沖縄"

CITY_PREF = {
    "札幌": "北海道", "函館": "北海道", "旭川": "北海道",
    "仙台": "宮城", "盛岡": "岩手", "青森": "青森", "秋田": "秋田",
    "山形": "山形", "福島": "福島", "郡山": "福島", "いわき": "福島",
    "水戸": "茨城", "宇都宮": "栃木", "前橋": "群馬", "高崎": "群馬",
    "さいたま": "埼玉", "川越": "埼玉", "千葉": "千葉", "船橋": "千葉",
    "柏": "千葉", "松戸": "千葉", "市川": "千葉",
    "新宿": "東京", "渋谷": "東京", "池袋": "東京", "品川": "東京",
    "横浜": "神奈川", "川崎": "神奈川", "相模原": "神奈川", "藤沢": "神奈川",
    "新潟": "新潟", "長岡": "新潟", "上越": "新潟", "金沢": "石川",
    "富山": "富山", "福井": "福井", "甲府": "山梨", "長野": "長野",
    "岐阜": "岐阜", "静岡": "静岡", "浜松": "静岡", "名古屋": "愛知",
    "豊田": "愛知", "岡崎": "愛知", "一宮": "愛知", "津": "三重", "四日市": "三重",
    "大津": "滋賀", "京都": "京都", "大阪": "大阪", "堺": "大阪",
    "神戸": "兵庫", "姫路": "兵庫", "尼崎": "兵庫", "奈良": "奈良",
    "和歌山": "和歌山", "鳥取": "鳥取", "松江": "島根", "岡山": "岡山",
    "広島": "広島", "福山": "広島", "山口": "山口", "下関": "山口",
    "徳島": "徳島", "高松": "香川", "松山": "愛媛", "高知": "高知",
    "福岡": "福岡", "北九州": "福岡", "久留米": "福岡", "佐賀": "佐賀",
    "長崎": "長崎", "熊本": "熊本", "大分": "大分", "宮崎": "宮崎",
    "鹿児島": "鹿児島", "那覇": "沖縄",
}

CATEGORY_CAPS = {
    "事件・犯罪": 8, "交通事故": 6, "火災・労災": 5,
    "詐欺・サイバー": 6, "裁判・捜査": 6,
}
AREA_CAP = 7        # 1地域あたりの上限
SOURCE_CAP = 4      # 1配信元あたりの上限

FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
AGE_RE = re.compile(r"\d+歳|\d+代|[（(]\d{1,3}(?:歳)?[)）]")
QUOTE_RE = re.compile(r"[「『｢]([^」』｣]{5,})[」』｣]")

# 見出し照合用の語（一般的すぎて同一事件の手がかりにならない語）
GENERIC_WORDS = set("""
事件 事故 火災 死亡 死者 負傷 重体 重傷 軽傷 逮捕 容疑 容疑者 判決 求刑
起訴 送検 被告 裁判 警察 県警 警視庁 署 市 町 村 区 駅 午前 午後 現在
発表 現場 男性 女性 男 女 歳 代 疑い 会社員 会社役員 無職 自営業 高校生
大学生 生徒 児童 少年 少女 氏 新聞 ニュース 速報 続報 映像 写真 画像
動画 記事 取材 取材中 容疑で 逮捕さ 判明 確認 関係 今後 被害 死亡事故
交通事故 住宅火災 建物火災 火事 全焼 半焼 出火 炎上 衝突 追突 横転 運転
運転手 運転者 車 自動車 乗用車 軽自動車 トラック トレーラー バイク 自転車
病院 搬送 救急 消防 消防署 救助 消火 活動 警察官 検察 検察官 弁護士
""".split())
PLACE_HINTS = ("道", "駅", "線", "港", "山", "川", "橋", "城", "区", "市", "町", "村", "県")


def distinctive_tokens(title):
    """見出しから固有名詞寄りの語を取り出す（同一事件の照合用）。"""
    toks = set()
    for w in re.findall(r"[ァ-ヴー]{2,}|[一-龥]{2,}|[ぁ-ん]{3,}", title):
        if w in GENERIC_WORDS or len(w) < 2:
            continue
        toks.add(w)
    for pref in PREF_REGION:
        if pref in title:
            toks.add(pref)
    for city in CITY_PREF:
        if city in title:
            toks.add(city)
    return toks


def likely_same_event(a, b):
    """見出しの文面が違っても、同じ固有名詞が3つ以上重なれば同一事件とみなす。"""
    ta, tb = a["title"], b["title"]
    la, lb = location_terms(ta), location_terms(tb)
    if la and lb and not (la & lb):
        return False
    shared = distinctive_tokens(ta) & distinctive_tokens(tb)
    if len(shared) < 3:
        return False
    return any(
        w in PREF_REGION or w in CITY_PREF or any(h in w for h in PLACE_HINTS)
        for w in shared
    )


def log(msg):
    print(msg, flush=True)


def fetch_feed(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as res:
        return res.read()


def parse_pubdate(text):
    if not text:
        return None
    text = text.strip()
    try:
        if "," in text:
            dt = parsedate_to_datetime(text)
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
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
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).replace("\u3000", " ").strip()


def norm_title(t):
    t = t.translate(FW_DIGITS)
    t = re.sub(r"[（(][^）)]*(テレビ|放送|ニュース|新聞|デジタル|ドットコム|朝日|共同通信|時事|読売|産経|毎日|FNN|TBS|日テレ)[^）)]*[）)]", "", t)
    t = re.sub(r"\s*[-–]\s*Yahoo!ニュース.*$", "", t)
    t = re.sub(r"【[^】]*】", "", t)
    return re.sub(r"[\s\u3000・、。,.!?！？「」『』…××\-–—:：]", "", t)


def bigrams(s):
    return {s[i:i + 2] for i in range(len(s) - 1)}


def title_similarity(a, b):
    A, B = bigrams(norm_title(a)), bigrams(norm_title(b))
    if not A or not B:
        return 0.0
    return len(A & B) / min(len(A), len(B))


def location_terms(title):
    terms = set()
    for pref in PREF_REGION:
        if re.search(pref + r"(都|府|県)", title) or \
           re.search(r"(^|[、。\s「（/・])" + pref + r"([市町村\s、。）」・]|$)", title):
            terms.add(pref)
    for city, pref in CITY_PREF.items():
        if city in title:
            terms.add(pref)
    return terms


def same_event(a, b, th=0.30):
    """見出しの言い回しが違っても同一事件と判断できる場合を拾う。"""
    ta, tb = a["title"], b["title"]
    la, lb = location_terms(ta), location_terms(tb)
    if la and lb and not (la & lb):
        return False
    ts = title_similarity(ta, tb)
    if ts >= 0.7:
        return True
    if a["source"] == b["source"] and ts >= 0.5:
        return True
    if ts < th:
        # 同じ配信元・同じ地域で、見出しの語がかなり重なる場合は同一事件とみなす
        if a["source"] == b["source"] and la and (la & lb):
            A, B = bigrams(norm_title(ta)), bigrams(norm_title(tb))
            if A and B and len(A & B) / min(len(A), len(B)) >= 0.25:
                return True
        return False
    if ts >= 0.45 and (la & lb):
        return True
    na, nb = ta.translate(FW_DIGITS), tb.translate(FW_DIGITS)
    if set(AGE_RE.findall(na)) & set(AGE_RE.findall(nb)):
        return True
    if set(QUOTE_RE.findall(na)) & set(QUOTE_RE.findall(nb)):
        return True
    return False


def excluded(text):
    if any(w in text for w in HARD_EXCLUDE_WORDS):
        return True
    # 「啓発・イベント」に当たる語があっても、逮捕・判決などの報道の結論が
    # 入っていれば記事として残す
    if any(w in text for w in LEGAL_WORDS):
        return False
    if any(w in text for w in EXCLUDE_WORDS):
        return True
    return any(re.search(p, text) for p in EXCLUDE_REGEX)


def has_event_word(title):
    return any(w in title for w in EVENT_WORDS)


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
    for pref, area in PREF_REGION.items():
        if pref in title:
            return area, pref
    for city, pref in CITY_PREF.items():
        if city in title:
            return PREF_REGION[pref], city
    return "全国・不明", ""


def make_summary(desc, title, kind):
    """配信元RSSのリード文から要約を作る（Google News は見出しの繰り返しなので使わない）。"""
    if not desc:
        return ""
    if kind == "gnews":
        return ""
    text = clean_text(desc)
    if not text or len(text) < 20:
        return ""
    if norm_title(text)[:40] == norm_title(title)[:40]:
        return ""
    # 最初の1〜2文、最大130文字
    out = ""
    for sentence in re.findall(r"[^。]*。|[^。]+$", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(out) + len(sentence) > 150 and out:
            break
        out += sentence
        if len(out) >= 60:
            break
    out = out.strip()
    if len(out) > 150:
        out = out[:150].rstrip("、") + "…"
    return out


def collect_articles():
    """全フィードから直近の関連記事を集め、重複を除いて新しい順に返す。"""
    now = datetime.now(JST)
    limit_dt = now - timedelta(hours=WINDOW_HOURS)
    by_url = {}

    for default_source, url, kind in FEEDS:
        try:
            raw = fetch_feed(url)
            root = ET.fromstring(raw)
        except Exception as e:  # フィード単位で失敗を握って続行
            log(f"[warn] フィード取得失敗: {url[:70]}... ({e})")
            continue
        channel = root.find("channel")
        if channel is None:
            log(f"[warn] channel が見つからない: {url[:70]}...")
            continue
        items = channel.findall("item")
        kept = 0
        for item in items:
            title = clean_text(item.findtext("title"))
            link = (item.findtext("link") or "").strip()
            if not title or not link:
                continue
            published = parse_pubdate(item.findtext("pubDate"))
            if published is None or published < limit_dt:
                continue
            # 出典
            source = default_source
            src_el = item.find("source")
            if src_el is not None and src_el.text:
                source = src_el.text.strip()
            # 媒体名の表記ゆれをそろえる（株式会社の有無で別媒体扱いにならないように）
            source = re.sub(r"\s*(株式会社|（株）|\(株\))\s*$", "", source)
            if any(tok in source.lower() for tok in BLOCKED_SOURCE_TOKENS):
                continue
            # Google News はタイトル末尾に「 - 媒体名」が付くので取り除く
            if source and title.endswith(" - " + source):
                title = title[: -(len(source) + 3)].strip()
            if not source:
                source = "ニュース配信元"
            if excluded(title) or not has_event_word(title):
                continue
            title = re.sub(r"^【(写真・画像|写真|画像|動画|速報|事件|事故)】", "", title).strip()
            title = re.sub(r"\s*-\s*(写真・画像|画像|写真).*$", "", title).strip()
            area, area_hint = detect_area(title)
            if area == "全国・不明" and any(w in title for w in FOREIGN_WORDS):
                continue
            category = classify(title)
            if category is None:
                continue
            desc = item.findtext("description") or ""
            article = {
                "title": title,
                "category": category,
                "area": area,
                "area_hint": area_hint,
                "source": source,
                "url": link,
                "published": published.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
                "summary": make_summary(desc, title, kind),
                "_dt": published,
                "_key": norm_title(title),
            }
            old = by_url.get(link)
            if old is None or published > old["_dt"]:
                if old is None:
                    kept += 1
                by_url[link] = article
        log(f"[ok] {url[:60]}... items={len(items)} 関連={kept}")

    articles = sorted(by_url.values(), key=lambda x: x["_dt"], reverse=True)

    # 見出しが同じもの／同一事件の別配信を除く（同じ事件で概要がある版はそちらを使う）
    unique = []
    for a in articles:
        twin = None
        for b in unique:
            if b["_key"] == a["_key"] or same_event(a, b) or likely_same_event(a, b):
                twin = b
                break
        if twin is not None:
            if not twin["summary"] and a["summary"]:
                twin["summary"] = a["summary"]
            continue
        unique.append(a)
    log(f"[dedupe] {len(articles)} -> {len(unique)}")
    return unique


def select_articles(articles):
    """カテゴリ・地域・配信元の上限を守って掲載分を選ぶ。

    同じ1時間以内なら、配信元のリード文（概要）がある記事を優先して選ぶ。
    表示は published の新しい順に並べ直す。
    """
    chosen, used = [], set()
    cat_n, area_n, src_n = Counter(), Counter(), Counter()

    def order(a):
        return (
            a["_dt"].replace(minute=0, second=0, microsecond=0),
            1 if a["summary"] else 0,
            a["_dt"],
        )

    ranked = sorted(articles, key=order, reverse=True)

    def add(a):
        chosen.append(a)
        used.add(a["url"])
        cat_n[a["category"]] += 1
        area_n[a["area"]] += 1
        src_n[a["source"]] += 1

    for a in ranked:
        if len(chosen) >= MAX_ARTICLES:
            break
        if a["url"] in used:
            continue
        if cat_n[a["category"]] >= CATEGORY_CAPS[a["category"]]:
            continue
        if area_n[a["area"]] >= AREA_CAP:
            continue
        if src_n[a["source"]] >= SOURCE_CAP:
            continue
        add(a)

    # 記事が少ない時間帯は上限を緩めて補充（掲載期間は変えない）
    if len(chosen) < MAX_ARTICLES:
        for a in ranked:
            if len(chosen) >= MAX_ARTICLES:
                break
            if a["url"] in used:
                continue
            if cat_n[a["category"]] >= CATEGORY_CAPS[a["category"]] + 2:
                continue
            if area_n[a["area"]] >= AREA_CAP + 3:
                continue
            if src_n[a["source"]] >= SOURCE_CAP + 2:
                continue
            add(a)

    # それでも少ないときは上限をさらに緩める（掲載期間は変えない）
    if len(chosen) < MIN_ARTICLES:
        for a in ranked:
            if len(chosen) >= MIN_ARTICLES:
                break
            if a["url"] in used:
                continue
            if cat_n[a["category"]] >= CATEGORY_CAPS[a["category"]] + 4:
                continue
            if src_n[a["source"]] >= SOURCE_CAP * 2:
                continue
            add(a)

    return sorted(chosen, key=lambda x: x["_dt"], reverse=True)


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
    # フッター: 最終更新行
    footer_line = (
        f"最終更新：{now.year}年{now.month}月{now.day}日 "
        f"{now.hour:02d}:{now.minute:02d}（JST）／見出しは各配信元のRSSに基づきます。"
    )
    html_text = re.sub(
        r"<p>最終更新：.*?</p>",
        "<p>" + footer_line + "</p>",
        html_text, count=1,
    )
    # 掲載期間の表記
    html_text = re.sub(
        r"<p>掲載対象：.*?</p>",
        f"<p>掲載対象：直近{data['window_hours']}時間に配信された事件・事故関連の記事です。</p>",
        html_text, count=1,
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
    if not articles:
        log("[abort] 取得できた関連記事が0件のため、index.html は上書きしません")
        return 0

    selected = select_articles(articles)
    log(f"掲載: {len(selected)} 件 / 候補 {len(articles)} 件")
    log("カテゴリ: " + str(dict(Counter(a["category"] for a in selected))))
    for a in selected:
        log(f"  {a['published'][5:16]} {a['category']} | {a['source'][:12]} | {a['title'][:52]}")

    old_data = load_existing_data(template_html)
    public_articles = [
        {k: v for k, v in a.items() if not k.startswith("_")} for a in selected
    ]
    if same_article_set(old_data, public_articles):
        log("[skip] 前回と同じ記事セットのため、ファイルは変更しません")
        return 0

    now = datetime.now(JST)
    data = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "window_hours": WINDOW_HOURS,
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
