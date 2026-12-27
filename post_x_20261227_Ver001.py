#!/usr/bin/env python3
"""新設法人アラート X（旧Twitter）自動投稿 Ver001
平日夕方のサイト更新後に site/status.json を読み、「○/○公表の新設法人○社（多い地域）」を1件投稿する。標準ライブラリのみ。
 - 認証は OAuth 2.0。Secrets の X_CLIENT_ID / X_CLIENT_SECRET / X_REFRESH_TOKEN が無ければ何もしない（＝設定するまでは無効）。
   Client ID/Secret は補助金・入札と同じXアプリのものでよい。X_REFRESH_TOKEN は投稿するアカウントでログインした状態で
   補助金リポジトリの x_auth_20261220_Ver001.py を実行して取得する。
 - リフレッシュトークンは使うたびに新しくなるので、最新のものを data/x_token.enc に暗号化して保存（鍵＝X_CLIENT_SECRET）。
 - 投稿済みの公表日を data/x_posted.json に残し、同じ公表日は二度投稿しない
   （祝日・年末年始は新しい公表が無く、同じ日に手動で再実行することもあるため）。
 - 新設0社の日、取得に異常（warnings）がある日は投稿しない
 - 会社名は載せない（件数と地域の集計だけ）
 - 本文にURLを入れると1投稿 $0.20、入れなければ $0.015（2026年の従量課金）。既定はURLなし。変数 X_WITH_URL=1 でURL入り。
使い方:  python3 post_x_20261227_Ver001.py            # 投稿
        python3 post_x_20261227_Ver001.py --dry-run  # 本文を表示するだけ
"""

import base64, hashlib, json, os, re, subprocess, sys, urllib.error, urllib.parse, urllib.request
from pathlib import Path

STATUS = Path(__file__).resolve().parent / "site" / "status.json"
POSTED = Path(__file__).resolve().parent / "data" / "x_posted.json"
ENDPOINT = "https://api.x.com/2/tweets"
KEYS = ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN")

def weight(text):
    """Xの文字数（日本語などは2、半角英数は1、URLは23）。上限280。"""
    text = re.sub(r"https?://\S+", "x" * 23, text)
    return sum(1 if (o <= 4351 or 8192 <= o <= 8205 or 8208 <= o <= 8223 or 8242 <= o <= 8247) else 2 for o in map(ord, text))

def compose(st, with_url, site_url):
    day = st["latest_publish"]
    m, d = int(day[5:7]), int(day[8:10])
    prefs = sorted(st.get("new_by_pref", {}).items(), key=lambda kv: -kv[1])
    tail = f"社名・市区町村の一覧はこちら {site_url}" if with_url else "社名・市区町村の一覧はプロフィールのリンクから（無料）"
    for k in (5, 3, 0):
        lines = [f"【{m}/{d}公表 新設法人】", f"全国で新しく{st['new']:,}社の法人番号が公表されました。"]
        if prefs[:k]:
            lines.append("多い地域：" + "／".join(f"{p}{n}社" for p, n in prefs[:k]))
        lines += [tail, "出典：国税庁法人番号公表サイトを加工して作成", "#新設法人 #会社設立 #法人営業"]
        text = "\n".join(lines)
        if weight(text) <= 280: return text
    return text

def last_posted():
    return json.loads(POSTED.read_text("utf-8"))["latest_publish"] if POSTED.exists() else ""

TOKEN_FILE = Path(__file__).resolve().parent / "data" / "x_token.enc"
TOKEN_URL = "https://api.x.com/2/oauth2/token"

def _openssl(args, data, secret):
    r = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-a", "-pass", "env:XTK", *args],
                       input=data, capture_output=True, env={**os.environ, "XTK": secret})
    if r.returncode: raise SystemExit("トークン保存ファイルの暗号処理に失敗: " + r.stderr.decode()[:200])
    return r.stdout

def load_refresh(seed, secret):
    """Secretsの初期トークン（seed）と、前回保存した最新トークンのどちらを使うか決める。"""
    h = hashlib.sha256(seed.encode()).hexdigest()
    if TOKEN_FILE.exists():
        st = json.loads(_openssl(["-d"], TOKEN_FILE.read_bytes(), secret))
        if st.get("seed") == h: return st["refresh_token"], h
    return seed, h  # 初回、または Secrets を入れ直した（再認証した）とき

def save_refresh(token, h, secret):
    TOKEN_FILE.write_bytes(_openssl([], json.dumps({"refresh_token": token, "seed": h}).encode(), secret))

def access_token(cid, secret, seed):
    rt, h = load_refresh(seed, secret)
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    req = urllib.request.Request(TOKEN_URL, method="POST",
        data=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt}).encode(),
        headers={"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: tok = json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Xのトークン更新に失敗（再認証が必要かも: x_auth で取り直して X_REFRESH_TOKEN を登録）: "
                         f"HTTP {e.code} {e.read().decode('utf-8', 'replace')[:300]}")
    if tok.get("refresh_token"): save_refresh(tok["refresh_token"], h, secret)  # 投稿の成否に関係なく先に保存
    return tok["access_token"]

def post(text, token):
    req = urllib.request.Request(ENDPOINT, data=json.dumps({"text": text}).encode(), method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"X投稿に失敗: HTTP {e.code} {e.read().decode('utf-8', 'replace')[:500]}")

def main():
    dry = "--dry-run" in sys.argv
    st = json.loads(STATUS.read_text("utf-8"))
    if st.get("warnings"): print("取得に異常があるため投稿しません:", st["warnings"]); return
    if not st.get("new"): print("新設0社のため投稿しません"); return
    if st["latest_publish"] <= last_posted():
        print(f"{st['latest_publish']} 公表分は投稿済みのため投稿しません（新しい公表なし）"); return
    text = compose(st, os.environ.get("X_WITH_URL") == "1", os.environ.get("SITE_URL", "https://shinsetsu.sirabe.jp"))
    print(text, f"\n（{weight(text)}/280）\n")
    if dry: return
    keys = [os.environ.get(k, "").strip() for k in KEYS]  # 貼り付け時の前後の空白・改行を除く
    if not all(keys):
        print("Xのキーが未設定のため投稿しません（GitHubのSecretsに", ", ".join(KEYS), "を登録すると有効になります）"); return
    res = post(text, access_token(*keys))
    POSTED.write_text(json.dumps({"latest_publish": st["latest_publish"]}) + "\n", "utf-8")
    print("投稿しました:", f"https://x.com/i/web/status/{res.get('data', {}).get('id', '')}")

if __name__ == "__main__":
    main()
