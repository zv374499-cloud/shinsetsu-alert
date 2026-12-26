#!/usr/bin/env python3
"""新設法人アラート（Ver002）

国税庁「法人番号公表サイト」の差分データ（毎日公表・登録不要・公共データ利用規約1.0=商用可/出典表示）から、
新しく法人番号が指定された会社（=新設法人）を取り出し、
都道府県・市区町村・法人種別・推定業種で絞れる一覧ページ／47都道府県ページ／RSS／県別CSVを作る。

  python3 shinsetsu_alert_20261221_Ver002.py          # 本番（法人番号公表サイトから取得）
  python3 shinsetsu_alert_20261221_Ver002.py --mock   # 架空データで画面確認
  python3 shinsetsu_alert_20261221_Ver002.py --csv FILE.csv [...]  # 手元の差分CSVを読み込む

標準ライブラリのみ。GitHub Actions（平日18時半JST）での実行を想定。
"""
import csv, datetime, html, io, json, os, random, re, sys, time, urllib.parse, urllib.request, zipfile
from http.cookiejar import CookieJar
from pathlib import Path

BASE = Path(__file__).resolve().parent
SITE = BASE / "site"
DATA = BASE / "data" / "companies.json"
SITE_URL = os.environ.get("SITE_URL", "https://shinsetsu.sirabe.jp")
SABUN = "https://www.houjin-bangou.nta.go.jp/download/sabun/"
TOKEN = "jp.go.nta.houjin_bangou.framework.web.common.CNSFWTokenProcessor.request.token"
UA = "Mozilla/5.0 (compatible; shinsetsu-alert/0.1)"
JST = datetime.timezone(datetime.timedelta(hours=9))
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", "35"))   # 指定日からこの日数だけ掲載
FETCH_FILES = int(os.environ.get("FETCH_FILES", "3"))  # 1回に取る差分ファイル数（初回は多め、最大約40）
PAGE_MAX, INDEX_MAX = 500, 3000
PREFS = ["北海道","青森県","岩手県","宮城県","秋田県","山形県","福島県","茨城県","栃木県","群馬県","埼玉県","千葉県","東京都","神奈川県",
 "新潟県","富山県","石川県","福井県","山梨県","長野県","岐阜県","静岡県","愛知県","三重県","滋賀県","京都府","大阪府","兵庫県","奈良県","和歌山県",
 "鳥取県","島根県","岡山県","広島県","山口県","徳島県","香川県","愛媛県","高知県","福岡県","佐賀県","長崎県","熊本県","大分県","宮崎県","鹿児島県","沖縄県"]
SLUG = ["hokkaido","aomori","iwate","miyagi","akita","yamagata","fukushima","ibaraki","tochigi","gunma","saitama","chiba","tokyo","kanagawa",
 "niigata","toyama","ishikawa","fukui","yamanashi","nagano","gifu","shizuoka","aichi","mie","shiga","kyoto","osaka","hyogo","nara","wakayama",
 "tottori","shimane","okayama","hiroshima","yamaguchi","tokushima","kagawa","ehime","kochi","fukuoka","saga","nagasaki","kumamoto","oita","miyazaki","kagoshima","okinawa"]
KIND = {"301": "株式会社", "302": "有限会社", "303": "合名会社", "304": "合資会社", "305": "合同会社", "399": "その他の法人", "499": "その他"}
# 差分CSVの列（法人番号公表サイト「データ内容の解説」より。0始まり）
C_NO, C_PROC, C_CORR, C_UPD, C_NAME, C_KIND, C_PREF, C_CITY, C_STREET, C_POST, C_ASSIGN, C_LATEST, C_KANA, C_HIDE = 1, 2, 3, 4, 6, 8, 9, 10, 11, 15, 22, 23, 28, 29
# 法人名から業種を推定（先に当たったもの。精度は目安）
INDUSTRY = [("建設・工事", "建設|建築|工務|土木|住建|ホーム|リフォーム|塗装|設備|電設|電工|解体|防水|内装|外構|左官|鉄筋|足場"),
 ("不動産", "不動産|エステート|リアルティ|地所|レジデンス|ハウジング|プロパティ"),
 ("IT・Web", "システム|ソフト|テック|テクノロジ|デジタル|ＡＩ|AI|IT|ＩＴ|ウェブ|Web|WEB|ネット|データ|クラウド|アプリ|ラボ|DX"),
 ("製造", "製作所|工業|製造|工機|精機|精工|金属|化学|機械|製作|ファクトリー|マテリアル"),
 ("医療・介護・福祉", "介護|福祉|ケア|メディカル|クリニック|ヘルス|訪問|看護|薬局|デイ|整骨|鍼灸|治療院|歯科"),
 ("飲食・食品", "フード|食品|キッチン|ダイニング|カフェ|ラーメン|酒|ベーカリー|ミート|水産|農園|ファーム"),
 ("運輸・物流", "運輸|運送|物流|ロジ|エクスプレス|トランスポート|配送|輸送|陸運"),
 ("美容・サロン", "美容|ビューティ|サロン|ヘア|エステ|ネイル|コスメ"),
 ("コンサル・士業", "コンサル|パートナーズ|マネジメント|アドバイザ|会計|税理|労務|ソリューション"),
 ("投資・資産管理", "ホールディングス|キャピタル|インベスト|アセット|ファンド|投資|資産"),
 ("商社・販売", "商事|商会|物産|トレーディング|貿易|販売|ストア|ショップ|マート"),
 ("教育・人材", "教育|スクール|塾|アカデミー|キャリア|人材|スタッフ|エージェント"),
 ("エネルギー・環境", "エネルギー|ソーラー|電力|太陽光|環境|リサイクル|エコ")]
WARN = []

def guess_ind(name):
    for label, pat in INDUSTRY:
        if re.search(pat, name): return label
    return "その他・不明"

# ---------------- 取得 ----------------
def fetch_csv_texts(n):
    """差分ダウンロード画面のトークンとファイル番号を読み、CSV(Unicode)の新しい順にn本取得"""
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    hd = {"User-Agent": UA, "Referer": SABUN}
    page = op.open(urllib.request.Request(SABUN, headers=hd), timeout=60).read().decode("utf-8", "replace")
    tok = re.search(r'name="' + re.escape(TOKEN) + r'"\s+value="([^"]+)"', page) or re.search(r'value="([^"]+)"\s+name="' + re.escape(TOKEN) + '"', page)
    if not tok: raise RuntimeError("トークンが見つかりません（画面の仕様変更の可能性）")
    # CSV・Unicode の節だけを対象にする（見つからなければ Shift-JIS の節）
    sec = re.split(r'id="xml-unicode"', re.split(r'id="csv-unicode"', page)[-1])[0] if 'id="csv-unicode"' in page else page
    nos = re.findall(r"doDownload\(\s*'?(\d+)'?\s*\)", sec)
    if not nos:
        print("---- 画面の先頭（調査用） ----\n" + re.sub(r"\s+", " ", page)[:3000])
        raise RuntimeError("ダウンロード番号が見つかりません（画面の仕様変更の可能性）")
    out = []
    for no in nos[:n]:
        time.sleep(3)
        body = urllib.parse.urlencode({TOKEN: tok.group(1), "event": "download", "selDlFileNo": no}).encode()
        raw = op.open(urllib.request.Request(SABUN + "index.html", data=body, headers={**hd, "Content-Type": "application/x-www-form-urlencoded"}), timeout=120).read()
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for nm in z.namelist():
                if nm.lower().endswith(".csv"): out.append(decode(z.read(nm)))
    return out

def decode(b):
    for enc in ("utf-8-sig", "cp932"):
        try: return b.decode(enc)
        except UnicodeDecodeError: pass
    return b.decode("utf-8", "replace")

def parse(text):
    """差分CSV → 新設（処理区分01=新規・訂正以外・最新・検索除外でない）の会社だけ"""
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 30 or r[C_PROC] != "01" or r[C_CORR] != "0" or r[C_LATEST] != "1" or r[C_HIDE] == "1": continue
        if r[C_KIND] in ("101", "201", "401"): continue          # 国の機関・自治体・外国会社は除く
        if r[C_PREF] not in PREFS: continue                        # 国外所在地は除く
        rows.append({"no": r[C_NO], "t": r[C_NAME], "k": KIND.get(r[C_KIND], "その他"), "p": r[C_PREF], "c": r[C_CITY],
                     "a": r[C_STREET], "z": r[C_POST], "d": r[C_ASSIGN] or r[C_UPD], "f": r[C_UPD], "kana": r[C_KANA], "i": guess_ind(r[C_NAME])})
    return rows

def mock_texts(today):
    random.seed(7)
    cities = {"岐阜県": ["岐阜市", "大垣市", "各務原市", "多治見市"], "東京都": ["港区", "渋谷区", "新宿区", "中央区"], "大阪府": ["大阪市北区", "堺市堺区"],
              "愛知県": ["名古屋市中区", "豊田市"], "大分県": ["大分市", "別府市"], "福岡県": ["福岡市博多区", "北九州市小倉北区"]}
    heads = ["ミライ", "サクラ", "アオイ", "ひかり", "ネクスト", "大和", "結", "コスモ", "ハヤテ", "ミナト"]
    tails = ["建設", "不動産", "システムズ", "製作所", "ケアサービス", "フーズ", "運輸", "ビューティー", "コンサルティング", "ホールディングス", "商事", "アカデミー", "ソーラー", "企画", "ラボ"]
    texts = []
    for back in range(3):
        day = (datetime.date.fromisoformat(today) - datetime.timedelta(days=back)).isoformat()
        buf = io.StringIO(); w = csv.writer(buf)
        for i in range(60):
            p = random.choice(list(cities)); kind = random.choice(["301", "301", "305", "305", "399"])
            name = ("株式会社" if kind == "301" else "合同会社" if kind == "305" else "一般社団法人") + random.choice(heads) + random.choice(tails)
            r = [""] * 30
            r[0] = str(i + 1); r[C_NO] = str(random.randint(10**12, 10**13 - 1)); r[C_PROC] = random.choice(["01"] * 6 + ["11", "12", "21"]); r[C_CORR] = "0"
            r[C_UPD] = day; r[C_NAME] = name; r[C_KIND] = kind; r[C_PREF] = p; r[C_CITY] = random.choice(cities[p]); r[C_STREET] = f"{random.randint(1,9)}丁目{random.randint(1,30)}番{random.randint(1,20)}号"
            r[C_POST] = f"{random.randint(100,999)}{random.randint(0,9999):04d}"; r[C_ASSIGN] = (datetime.date.fromisoformat(day) - datetime.timedelta(days=random.randint(1, 4))).isoformat()
            r[C_LATEST] = "1"; r[C_HIDE] = "0"
            w.writerow(r)
        texts.append(buf.getvalue())
    return texts

# ---------------- 生成 ----------------
def stem(p): return p if p == "北海道" else p[:-1]

def main():
    use_mock = "--mock" in sys.argv
    today = datetime.datetime.now(JST).date().isoformat()
    for d in (SITE / "rss", SITE / "csv", DATA.parent): d.mkdir(parents=True, exist_ok=True)
    db = {} if use_mock or not DATA.exists() else json.loads(DATA.read_text("utf-8"))
    if use_mock: texts = mock_texts(today)
    elif "--csv" in sys.argv: texts = [decode(Path(f).read_bytes()) for f in sys.argv[sys.argv.index("--csv") + 1:]]
    else:
        try: texts = fetch_csv_texts(FETCH_FILES)
        except Exception as e: texts = []; WARN.append(f"法人番号公表サイトから取得できません: {e}")
    cur = [x for t in texts for x in parse(t)]
    added = 0
    for x in cur:
        if x["no"] not in db: x["first"] = today; db[x["no"]] = x; added += 1
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    db = {k: x for k, x in db.items() if x["d"] >= cutoff}
    if not use_mock:  # 1社1行（毎日の差分が小さくなるように）
        DATA.write_text("{\n" + ",\n".join(json.dumps(k) + ":" + json.dumps(v, ensure_ascii=False, separators=(",", ":")) for k, v in sorted(db.items())) + "\n}\n", "utf-8")
    rows = sorted(db.values(), key=lambda x: (x["f"], x["d"], x["no"]), reverse=True)
    latest = rows[0]["f"] if rows else today
    for x in rows: x["n"] = x["f"] == latest
    build_index(rows, today, latest); build_pref_pages(rows, today); build_rss(rows); build_csv(rows)
    if not use_mock and not texts: WARN.append("差分ファイルを1本も取得できませんでした")
    new = [x for x in rows if x["n"]]
    st = {"date": today, "latest_publish": latest, "total": len(rows), "new": len(new), "added_this_run": added,
          "new_by_pref": {p: n for p in PREFS if (n := sum(1 for x in new if x["p"] == p))},
          "new_by_industry": {l: n for l, _ in INDUSTRY + [("その他・不明", "")] if (n := sum(1 for x in new if x["i"] == l))}, "warnings": WARN}
    (SITE / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), "utf-8")
    print(f"掲載 {len(rows)}社 / 最新公表日 {latest} の新設 {len(new)}社"); [print("警告:", w) for w in WARN]

def jrow(x): return {k: x[k] for k in ("t", "k", "p", "c", "d", "i", "n", "no")}

def fill(tpl, rep):
    for k, v in rep.items(): tpl = tpl.replace(k, v)
    return tpl

def build_index(rows, today, latest):
    links = "".join(f'<a href="{g}/">{stem(q)}<small>{sum(1 for x in rows if x["p"] == q)}</small></a>' for q, g in zip(PREFS, SLUG))
    out = fill((BASE / "template_20261221_Ver002.html").read_text("utf-8"), {
        "/*DATA*/[]": json.dumps([jrow(x) for x in rows[:INDEX_MAX]], ensure_ascii=False, separators=(",", ":")),
        "{{UPDATED}}": today, "{{LATEST}}": latest, "{{SITE}}": SITE_URL, "{{TOTAL}}": f"{len(rows):,}", "{{DAYS}}": str(KEEP_DAYS),
        "{{NNEW}}": f'{sum(1 for x in rows if x["n"]):,}', "<!--PREFLINKS-->": links,
        "/*INDS*/[]": json.dumps([l for l, _ in INDUSTRY] + ["その他・不明"], ensure_ascii=False)})
    (SITE / "index.html").write_text(out, "utf-8")

def item_html(x):
    b = ('<span class="badge b-new">新着</span>' if x["n"] else "") + f'<span class="badge b-cat">{html.escape(x["i"])}</span>'
    return (f'<li class="item">{b}<b>{html.escape(x["t"])}</b><div class="meta"><span>{html.escape(x["k"])}</span>'
            f'<span>{html.escape(x["c"])}</span><span>指定 {x["d"]}</span>'
            f'<a href="https://www.houjin-bangou.nta.go.jp/henkorireki-johoto.html?selHouzinNo={x["no"]}" target="_blank" rel="noopener nofollow">法人番号 {x["no"]}</a></div></li>')

def build_pref_pages(rows, today):
    tpl = (BASE / "template_pref_20261221_Ver002.html").read_text("utf-8")
    ym = f"{today[:4]}年{int(today[5:7])}月"
    nav = "".join(f'<a href="../{g}/">{stem(q)}</a>' for q, g in zip(PREFS, SLUG))
    urls = [f"{SITE_URL}/"]
    for p, slug in zip(PREFS, SLUG):
        r = [x for x in rows if x["p"] == p]
        cities = {}
        for x in r: cities[x["c"]] = cities.get(x["c"], 0) + 1
        top = sorted(cities.items(), key=lambda kv: -kv[1])[:12]
        inds = {}
        for x in r: inds[x["i"]] = inds.get(x["i"], 0) + 1
        desc = (f"{p}で新しく設立された会社{len(r)}社（直近{KEEP_DAYS}日）を毎日更新。" + ("市区町村別：" + "、".join(f"{c}{n}社" for c, n in top[:4]) + "。" if top else "")
                + "法人番号公表サイトの公開データから自動作成。")
        out = fill(tpl, {"{{PREF}}": p, "{{SLUG}}": slug, "{{YM}}": ym, "{{UPDATED}}": today, "{{SITE}}": SITE_URL, "{{DAYS}}": str(KEEP_DAYS),
            "{{N}}": str(len(r)), "{{NNEW}}": str(sum(1 for x in r if x["n"])), "{{NK}}": str(sum(1 for x in r if x["k"] == "株式会社")),
            "{{NG}}": str(sum(1 for x in r if x["k"] == "合同会社")), "{{DESC}}": html.escape(desc[:160]), "{{PREF_Q}}": urllib.parse.quote(p), "{{NAV}}": nav,
            "{{CITIES}}": "".join(f"<span>{html.escape(c)} <b>{n}</b></span>" for c, n in top),
            "{{INDS}}": "".join(f"<span>{html.escape(c)} <b>{n}</b></span>" for c, n in sorted(inds.items(), key=lambda kv: -kv[1])),
            "{{MORE}}": (f'<p class="more">ほか{len(r) - PAGE_MAX}社は <a href="../?pref={urllib.parse.quote(p)}">一覧ページ</a> で絞り込めます。</p>' if len(r) > PAGE_MAX else ""),
            "{{LIST}}": "".join(item_html(x) for x in r[:PAGE_MAX]) or "<li>直近の新設法人はありません。</li>"})
        d = SITE / slug; d.mkdir(parents=True, exist_ok=True); (d / "index.html").write_text(out, "utf-8")
        urls.append(f"{SITE_URL}/{slug}/")
    (SITE / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<url><loc>{u}</loc><lastmod>{today}</lastmod><changefreq>daily</changefreq></url>" for u in urls) + "</urlset>", "utf-8")
    (SITE / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n", "utf-8")

def build_rss(rows):
    for p in PREFS:
        items = [x for x in rows if x["p"] == p][:50]
        body = "".join(f"<item><title>{html.escape(x['t'])}（{html.escape(x['c'])}・{html.escape(x['i'])}）</title><link>{SITE_URL}/{SLUG[PREFS.index(p)]}/</link>"
                       f"<guid isPermaLink=\"false\">{x['no']}</guid><description>{html.escape(x['k'] + ' / ' + x['c'] + x['a'] + ' / 指定 ' + x['d'])}</description></item>" for x in items)
        (SITE / "rss" / f"{p}.xml").write_text(f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>{p}の新設法人</title>'
            f"<link>{SITE_URL}/</link><description>出典：国税庁法人番号公表サイト（国税庁）を加工して作成</description>{body}</channel></rss>", "utf-8")

def build_csv(rows):
    """無料版：県別・直近7日分のCSV（Excelで開けるようBOM付きUTF-8）。有料版はここを全期間・全項目に"""
    if not rows: return
    cut = (datetime.date.fromisoformat(rows[0]["f"]) - datetime.timedelta(days=7)).isoformat()
    for p, slug in zip(PREFS, SLUG):
        buf = io.StringIO(); w = csv.writer(buf)
        w.writerow(["法人番号", "法人名", "フリガナ", "種別", "市区町村", "所在地", "郵便番号", "法人番号指定日", "推定業種"])
        for x in rows:
            if x["p"] == p and x["f"] >= cut: w.writerow([x["no"], x["t"], x["kana"], x["k"], x["c"], x["a"], x["z"], x["d"], x["i"]])
        w.writerow([]); w.writerow(["出典：国税庁法人番号公表サイト（国税庁）を加工して作成"])
        (SITE / "csv" / f"{slug}.csv").write_text("\ufeff" + buf.getvalue(), "utf-8")

if __name__ == "__main__":
    main()
