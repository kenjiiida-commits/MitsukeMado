#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
みつけ窓 (Mitsuke-mado) v0.5.0
Ubuntu の初心者が、やりたいことからソフトを見つけて、
ボタン1つで入れたり・開いたり・消したりできるソフト。

License: MIT  (c) 2026 飯田顕治
"""

import ast
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import html
import urllib.parse
import urllib.request

from PySide6.QtCore import QProcess, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QPainter,
                           QPixmap)
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

APP_NAME = "みつけ窓"
APP_VERSION = "0.5.0"
HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(HERE, "catalog.json")

LEVEL_COLOR = {"かんたん": "#2e7d32", "ふつう": "#1565c0", "上級者向け": "#c62828"}
AVATAR_COLORS = ["#e57373", "#64b5f6", "#81c784", "#ffb74d", "#ba68c8",
                 "#4db6ac", "#f06292", "#7986cb", "#a1887f", "#90a4ae"]


# ----------------------------------------------------------------- 調べる
def run(cmd, timeout=60):
    if shutil.which(cmd[0]) is None:
        return ""
    try:
        env = dict(os.environ, LC_ALL="C.UTF-8", LANG="C.UTF-8", LANGUAGE="")
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, env=env).stdout
    except Exception:
        return ""


def installed_state():
    """今入っているもの: {"apt": set, "snap": set, "flatpak": set}"""
    dpkg = run(["dpkg-query", "-W", "-f=${Package} ${db:Status-Status}\n"])
    snap = run(["snap", "list"])
    flat = run(["flatpak", "list", "--app", "--columns=application"])
    return {
        "apt": {l.split()[0] for l in dpkg.splitlines()
                if l.endswith(" installed")},
        "snap": {l.split()[0] for l in snap.splitlines()[1:] if l.split()},
        "flatpak": {l.strip() for l in flat.splitlines() if "." in l},
    }


def is_installed(app, state):
    kind = "apt" if app["kind"] == "github" else app["kind"]
    return app["pkg"] in state.get(kind, set())


def desktop_file(app):
    """起動に使う .desktop ファイルを探す。"""
    kind, pkg = app["kind"], app["pkg"]
    want = app.get("desktop")
    cands = []
    if kind in ("apt", "github"):
        for line in run(["dpkg", "-L", pkg]).splitlines():
            if line.startswith("/usr/share/applications/") and \
                    line.endswith(".desktop"):
                cands.append(line)
    elif kind == "snap":
        cands = sorted(glob.glob(
            f"/var/lib/snapd/desktop/applications/{pkg}_*.desktop"))
    elif kind == "flatpak":
        for base in (os.path.expanduser(
                "~/.local/share/flatpak/exports/share/applications"),
                "/var/lib/flatpak/exports/share/applications"):
            p = os.path.join(base, pkg + ".desktop")
            if os.path.exists(p):
                cands.append(p)
    if want:
        for c in cands:
            if os.path.basename(c) == want:
                return c
    shown = [c for c in cands if not desktop_hidden(c)]
    return (shown or cands or [""])[0]


def desktop_hidden(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
        return bool(re.search(r"^NoDisplay\s*=\s*true", text, re.M | re.I))
    except Exception:
        return False


def desktop_icon(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("Icon="):
                    return line[5:].strip()
    except Exception:
        pass
    return ""


def make_icon(app, path):
    """入っていればそのアイコン、なければ頭文字のアイコン。"""
    name = desktop_icon(path) if path else ""
    if name:
        icon = QIcon(name) if os.path.isabs(name) else QIcon.fromTheme(name)
        if not icon.isNull():
            return icon.pixmap(48, 48)
    pm = QPixmap(48, 48)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    color = AVATAR_COLORS[sum(map(ord, app["name"])) % len(AVATAR_COLORS)]
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(0, 0, 48, 48, 10, 10)
    p.setPen(QColor("white"))
    f = QFont()
    f.setPixelSize(24)
    f.setBold(True)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignCenter, app["name"][0].upper())
    p.end()
    return pm


# --------------------------------------------------- インストール後の設定
def mozc_input():
    key = ["org.gnome.desktop.input-sources", "sources"]
    cur = run(["gsettings", "get"] + key).strip()
    if not cur:
        return "入力ソースの設定が見つかりませんでした"
    if cur.startswith("@a(ss)"):
        cur = cur[6:].strip()
    try:
        sources = list(ast.literal_eval(cur))
    except Exception:
        return "入力ソースを読み取れませんでした"
    if ("ibus", "mozc-jp") not in sources:
        sources.append(("ibus", "mozc-jp"))
        val = "[" + ", ".join(f"('{a}', '{b}')" for a, b in sources) + "]"
        subprocess.run(["gsettings", "set"] + key + [val])
    return ("入力ソースに Mozc を追加しました。右上の入力メニューで「日本語 (Mozc)」"
            "を選ぶと使えます（出てこないときはログインし直してください）")


AFTER = {"mozc_input": mozc_input}


# ----------------------------------------------------- 命令（台本）づくり
# 管理者の権限で動く「お手伝い役」。管理者しか書き換えられない場所に置き、
# みつけ窓からはソフトの名前だけを渡す（入れ方は お手伝い役が catalog.json から決める）。
HELPER_INSTALLED = "/usr/lib/mitsuke-mado/mitsuke-helper"


def helper_path():
    if os.path.exists(HELPER_INSTALLED):
        return HELPER_INSTALLED
    return os.path.join(HERE, "mitsuke-helper")    # 開発中（DEB で入れていないとき）


UPDATE_PARTS = [
    ("apt", "Ubuntu のソフト（apt）"),
    ("snap", "Snap のソフト"),
    ("flatpak", "Flatpak のソフト"),
]


def helper_args(action, apps):
    return [helper_path(), action] + [a["pkg"] for a in apps]


def split_log(log):
    """記録を ##BEGIN ごとに分ける: {名前: その部分の記録}"""
    parts, cur = {}, None
    for line in log.splitlines():
        if line.startswith("##BEGIN "):
            cur = line[8:].strip()
            parts[cur] = ""
        elif cur is not None:
            parts[cur] += line + "\n"
    return parts


def step_results(log):
    """{名前: True/False}"""
    res = {}
    for line in log.splitlines():
        if line.startswith("##APP "):
            name, _, r = line[6:].strip().rpartition(" ")
            res[name] = (r == "ok")
    return res


# ------------------------------------------------- エラーをやさしい言葉に
ERROR_RULES = [
    (r"has running apps|running apps",
     "使っている最中のソフトがあるため、新しくできませんでした。",
     "そのソフトを閉じてから、もう一度押してください。"),
    (r"##NODEB",
     "配布ファイル（DEB）が見つかりませんでした。",
     "作者がまだ公開していないか、公開の準備中の可能性があります。"
     "GitHub のページを確かめてください。"),
    (r"Temporary failure resolving|Could not resolve|Network is unreachable|"
     r"cannot communicate with server|dial tcp|no such host|"
     r"Failed to fetch|Unable to connect",
     "インターネットにつながっていないようです。",
     "Wi-Fi やケーブルを確かめてから、もう一度押してください。"),
    (r"Could not get lock|lock-frontend|is held by process|"
     r"another process|change in progress",
     "ほかのインストールや更新が動いています。",
     "「ソフトウェアの更新」などが終わるまで数分待ってから、もう一度押してください。"),
    (r"dpkg was interrupted",
     "前回のインストールが途中で止まったままです。",
     "端末で「sudo dpkg --configure -a」を実行してから、もう一度押してください。"),
    (r"Unable to locate package|has no installation candidate|"
     r"snap \"[^\"]+\" not found|No remote refs found|Nothing matches",
     "このソフトが見つかりませんでした。",
     "名前が変わったか、この Ubuntu では配られていない可能性があります。"
     "みつけ窓の新しい版で直るかもしれません。"),
    (r"No space left|not enough disk space|You don't have enough free space",
     "パソコンの空き容量が足りません。",
     "いらないファイルを消して空きを作ってから、もう一度押してください。"),
    (r"unmet dependencies|held broken packages",
     "ほかのソフトとの組み合わせがうまくいきません。",
     "先に「ソフトウェアの更新」でパソコンを最新にしてから、もう一度押してください。"),
    (r"requires classic confinement",
     "特別な許可が必要なソフトです。",
     "みつけ窓の不具合の可能性があります。作者に知らせてください。"),
]


def explain_error(log, code):
    if code in (126, 127) and "##RESULT" not in log:
        return ("パスワードの入力がキャンセルされました。",
                "入れるには、パソコンにログインするときのパスワードが必要です。")
    for pattern, what, todo in ERROR_RULES:
        if re.search(pattern, log, re.I):
            return what, todo
    return ("うまくいきませんでした。",
            "少し時間をおいて、もう一度押してみてください。"
            "何度も失敗するときは「詳しい記録」を見てください。")


# ---------------------------------------------------- お気に入りの保存
CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME")
                          or os.path.expanduser("~/.config"), "mitsuke-mado")
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME")
                         or os.path.expanduser("~/.cache"), "mitsuke-mado")
FAV_PATH = os.path.join(CONFIG_DIR, "favorites.json")


def load_favorites():
    try:
        with open(FAV_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return [x for x in data if isinstance(x, str)]
    except Exception:
        return []


def save_favorites(favs):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = FAV_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(favs, f, ensure_ascii=False, indent=1)
        os.replace(tmp, FAV_PATH)
    except Exception:
        pass


# ------------------------------------- くわしい情報（説明文と画面写真）を集める
UA = {"User-Agent": f"mitsuke-mado/{APP_VERSION}"}
DEP11_GLOBS = ["/var/lib/apt/lists/*_dep11_Components-*.yml.gz",
               "/var/lib/swcatalog/yaml/*.yml.gz",
               "/var/cache/swcatalog/yaml/*.yml.gz"]
FLATPAK_APPSTREAM = [
    "/var/lib/flatpak/appstream/flathub/x86_64/active/appstream.xml.gz",
    os.path.expanduser(
        "~/.local/share/flatpak/appstream/flathub/x86_64/active/appstream.xml.gz"),
]


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def pick_size(cands, want=740):
    """[(幅, url)] から、表示に向いた大きさのものを選ぶ。"""
    cands = [c for c in cands if c[1]]
    if not cands:
        return ""
    big = sorted(c for c in cands if c[0] >= want)
    return big[0][1] if big else max(cands)[1]


def localized(d, lang="ja"):
    if isinstance(d, dict):
        return d.get(lang) or d.get("ja_JP") or d.get("C") or ""
    return d or ""


def readable(text):
    """日本語か英語など（ラテン文字）で書かれているか。"""
    text = re.sub(r"<[^>]+>", "", text or "")
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    good = sum(1 for c in letters
               if ord(c) < 0x250 or 0x3000 <= ord(c) <= 0x9FFF
               or 0xFF00 <= ord(c) <= 0xFFEF)
    return good / len(letters) >= 0.7


def has_japanese(text):
    return bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", text or ""))


def dep11_info(d, base):
    """DEP-11 の1件分を、みつけ窓で使う形にする。"""
    def full(u):
        if not u:
            return ""
        return u if u.startswith("http") else base.rstrip("/") + "/" + u
    shots = []
    for sc in d.get("Screenshots") or []:
        cands = [(t.get("width", 0), full(t.get("url")))
                 for t in sc.get("thumbnails") or []]
        src = sc.get("source-image") or {}
        cands.append((src.get("width", 9999), full(src.get("url"))))
        u = pick_size(cands)
        if u:
            shots.append(u)
    return {"summary": localized(d.get("Summary")),
            "description": localized(d.get("Description")),
            "homepage": (d.get("Url") or {}).get("homepage", ""),
            "shots": shots}


APT_INDEX = {"sig": None, "data": {}}
APT_LOCK = threading.Lock()
WANTED_APT = set()       # 一覧に載っている apt のソフト（起動時に入れる）


def dep11_files():
    return sorted({p for g in DEP11_GLOBS for p in glob.glob(g)})


def dep11_signature(files):
    sig = []
    for p in files:
        try:
            st = os.stat(p)
            sig.append([p, st.st_size, int(st.st_mtime)])
        except OSError:
            pass
    return sig


def build_apt_index(wanted):
    """DEP-11 を1回だけ全部読んで、一覧にあるソフトの情報をまとめて覚える。
    結果は ~/.cache/mitsuke-mado/apt-info.json に保存し、DEP-11 が
    変わるまで（apt update されるまで）使い回す。"""
    import gzip
    try:
        import yaml
    except ImportError:
        return {}
    files = dep11_files()
    sig = dep11_signature(files)
    with APT_LOCK:
        if APT_INDEX["sig"] == sig and wanted <= set(APT_INDEX["data"]):
            return APT_INDEX["data"]
        path = os.path.join(CACHE_DIR, "apt-info.json")
        try:
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            if saved.get("sig") == sig and wanted <= set(saved.get("data", {})):
                APT_INDEX.update(sig=sig, data=saved["data"])
                return APT_INDEX["data"]
        except Exception:
            pass
        data = {}
        for path_ in files:
            base, doc, hit = "", [], None
            try:
                with gzip.open(path_, "rt", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if not base and line.startswith("MediaBaseUrl:"):
                            base = line.split(":", 1)[1].strip()
                        if line.startswith("---"):
                            if hit and hit not in data:
                                try:
                                    data[hit] = dep11_info(
                                        yaml.safe_load("".join(doc)) or {}, base)
                                except Exception:
                                    pass
                            doc, hit = [], None
                            continue
                        doc.append(line)
                        if line.startswith("Package: "):
                            name = line[9:].strip()
                            if name in wanted:
                                hit = name
                    if hit and hit not in data:
                        try:
                            data[hit] = dep11_info(yaml.safe_load("".join(doc)) or {}, base)
                        except Exception:
                            pass
            except Exception:
                continue
        for w in wanted:              # 見つからなかったものも「なし」と覚える
            data.setdefault(w, {})
        APT_INDEX.update(sig=sig, data=data)
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"sig": sig, "data": data}, f, ensure_ascii=False)
            os.replace(path + ".tmp", path)
        except Exception:
            pass
        return data


def info_apt(pkg):
    """Ubuntu のソフト情報（DEP-11）から探す。"""
    return build_apt_index(WANTED_APT | {pkg}).get(pkg, {})


def info_snap(pkg):
    """snapd に聞く（ストアにつながります）。"""
    import http.client
    import socket

    class UnixHTTP(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(20)
            self.sock.connect("/run/snapd.socket")
    try:
        c = UnixHTTP("localhost", timeout=20)
        c.request("GET", "/v2/find?name=" + urllib.parse.quote(pkg))
        data = json.loads(c.getresponse().read().decode("utf-8"))
        r = (data.get("result") or [{}])[0]
    except Exception:
        return {}
    shots = [m.get("url") for m in r.get("media") or []
             if m.get("type") == "screenshot" and m.get("url")]
    desc = r.get("description", "")
    desc = "".join(f"<p>{html.escape(p)}</p>" for p in desc.split("\n\n") if p.strip())
    return {"summary": r.get("summary", ""), "description": desc,
            "homepage": r.get("website") or r.get("contact", ""), "shots": shots}


def text_of(v):
    """文字のはずのところに、文字以外が来ても困らないようにする。"""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return localized(v)
    return ""


def flathub_shots(screenshots):
    """Flathub の画面写真の一覧から、表示に向いた大きさの URL を集める。
    sizes は {"624x351": url} の形のときと、[{...}, ...] の形のときがある。"""
    def width_of(size, item=None):
        if isinstance(item, dict):
            for k in ("width", "w"):
                try:
                    return int(item[k])
                except (KeyError, TypeError, ValueError):
                    pass
            size = item.get("size") or item.get("scale") or size
        m_ = re.match(r"\s*(\d+)\s*x", str(size or ""))
        return int(m_.group(1)) if m_ else 0

    def url_of(item):
        if isinstance(item, str):
            return item if item.startswith("http") else ""
        if isinstance(item, dict):
            for k in ("src", "url", "image", "source"):
                v = item.get(k)
                if isinstance(v, str) and v.startswith("http"):
                    return v
            for v in item.values():
                if isinstance(v, str) and v.startswith("http"):
                    return v
        return ""

    shots = []
    for sc in screenshots or []:
        if not isinstance(sc, dict):
            continue
        sizes = sc.get("sizes") or sc.get("images") or []
        cands = []
        if isinstance(sizes, dict):
            for size, item in sizes.items():
                cands.append((width_of(size, item), url_of(item)))
        elif isinstance(sizes, list):
            for item in sizes:
                cands.append((width_of(None, item), url_of(item)))
        u = pick_size(cands)
        if u:
            shots.append(u)
    return shots


def info_flatpak(appid):
    """Flathub に聞く。説明が読めない言葉なら、パソコンの中の Flathub の一覧も見る。"""
    best, errors = {}, []
    base = "https://flathub.org/api/v2/appstream/" + urllib.parse.quote(appid)
    # 日本語 → 英語 → 言語の指定なし の順に試す（どれかが失敗しても次へ）
    for url in (base + "?locale=ja", base + "?locale=en", base):
        try:
            d = json.loads(http_get(url)) or {}
        except Exception as e:
            errors.append(f"{url.rsplit('?', 1)[-1] if '?' in url else 'no-locale'}: {e}")
            continue
        if not isinstance(d, dict):
            continue
        try:
            shots = flathub_shots(d.get("screenshots"))
        except Exception as e:
            errors.append(f"screenshots: {e}")
            shots = []
        urls = d.get("urls") if isinstance(d.get("urls"), dict) else {}
        info = {"summary": text_of(d.get("summary")),
                "description": text_of(d.get("description")),
                "homepage": text_of(urls.get("homepage")),
                "shots": shots}
        if not best.get("shots"):
            best = dict(info, summary="", description="")
        if (info["summary"] or info["description"]) and \
                readable(info["summary"] + info["description"]):
            info["shots"] = info["shots"] or best.get("shots", [])
            return info
    local = {}
    try:
        local = info_flatpak_local(appid)
    except Exception:
        pass
    if local and readable(local.get("summary", "") + local.get("description", "")):
        if best.get("shots") and not local.get("shots"):
            local["shots"] = best["shots"]
        return local
    if not best and errors:
        best = {"error": "Flathub から情報を取れませんでした（" + " / ".join(errors) + "）"}
    return best


def info_flatpak_local(appid):
    import gzip
    import xml.etree.ElementTree as ET
    for path in FLATPAK_APPSTREAM:
        if not os.path.exists(path):
            continue
        try:
            with gzip.open(path) as f:
                for _ev, el in ET.iterparse(f):
                    if el.tag != "component":
                        continue
                    if (el.findtext("id") or "") not in (appid, appid + ".desktop"):
                        el.clear()
                        continue
                    shots = []
                    for s in el.iter("screenshot"):
                        cands = [(int(i.get("width") or 0), (i.text or "").strip())
                                 for i in s.iter("image")]
                        u = pick_size(cands)
                        if u:
                            shots.append(u)
                    LANG = "{http://www.w3.org/XML/1998/namespace}lang"

                    def pick(tag):
                        found = {x.get(LANG, ""): x for x in el.findall(tag)}
                        return found.get("ja") or found.get("")
                    desc = pick("description")
                    desc = "".join(ET.tostring(x, encoding="unicode")
                                   for x in desc) if desc is not None else ""
                    summ = pick("summary")
                    summ = (summ.text or "") if summ is not None else ""
                    hp = ""
                    for u in el.iter("url"):
                        if u.get("type") == "homepage":
                            hp = (u.text or "").strip()
                    return {"summary": summ,
                            "description": desc, "homepage": hp, "shots": shots}
        except Exception:
            continue
    return {}


def info_github(repo):
    """README の中の画像を画面写真として使う。"""
    page = f"https://github.com/{repo}"
    shots = []
    try:
        text = http_get(f"https://raw.githubusercontent.com/{repo}/HEAD/README.md"
                        ).decode("utf-8", errors="replace")
        found = re.findall(r"!\[[^\]]*\]\(([^)\s]+)", text) + \
            re.findall(r"<img[^>]+src=[\"']([^\"']+)", text)
        for u in found:
            if not u.startswith("http"):
                u = f"https://raw.githubusercontent.com/{repo}/HEAD/" + u.lstrip("./")
            if re.search(r"\.(png|jpe?g|gif|webp)(\?|$)", u, re.I) and u not in shots:
                shots.append(u)
    except Exception:
        pass
    return {"summary": "", "description": "", "homepage": page, "shots": shots[:8]}


def app_info(app):
    kind = app["kind"]
    try:
        if kind == "apt":
            return info_apt(app["pkg"])
        if kind == "snap":
            return info_snap(app["pkg"])
        if kind == "flatpak":
            return info_flatpak(app["pkg"])
        if kind == "github":
            return info_github(app["repo"])
    except Exception:
        pass
    return {}


def cached_image(url):
    """画像をダウンロードして、置き場所を返す（一度取ったものは使い回す）。"""
    import hashlib
    d = os.path.join(CACHE_DIR, "shots")
    os.makedirs(d, exist_ok=True)
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1][:6] or ".img"
    path = os.path.join(d, hashlib.sha1(url.encode()).hexdigest() + ext)
    if not os.path.exists(path):
        data = http_get(url, timeout=30)
        with open(path + ".part", "wb") as f:
            f.write(data)
        os.replace(path + ".part", path)
    return path


# ---------------------------------------------- 検索（ひらがな・カタカナを区別しない）
# 英語の名前に、日本語での呼び方を足して、ひらがなでも見つかるようにする
READINGS = {
    "excel": "エクセル", "word": "ワード", "powerpoint": "パワーポイント パワポ",
    "office": "オフィス", "outlook": "アウトルック", "onenote": "ワンノート",
    "access": "アクセス", "publisher": "パブリッシャー",
    "photoshop": "フォトショップ フォトショ", "illustrator": "イラストレーター イラレ",
    "premiere": "プレミア", "lightroom": "ライトルーム", "acrobat": "アクロバット",
    "indesign": "インデザイン", "autocad": "オートキャド", "fusion": "フュージョン",
    "zoom": "ズーム", "discord": "ディスコード", "slack": "スラック",
    "telegram": "テレグラム", "signal": "シグナル", "steam": "スチーム",
    "minecraft": "マインクラフト マイクラ", "chrome": "クローム グーグルクローム",
    "edge": "エッジ", "firefox": "ファイアフォックス ファイヤーフォックス",
    "thunderbird": "サンダーバード", "spotify": "スポティファイ",
    "itunes": "アイチューンズ", "notion": "ノーション", "evernote": "エバーノート",
    "visual studio code": "ブイエスコード", "vscode": "ブイエスコード",
    "virtualbox": "バーチャルボックス", "kindle": "キンドル", "winamp": "ウィナンプ",
    "7-zip": "セブンジップ", "lhaplus": "ラプラス", "audacity": "オーダシティ",
    "obs": "オービーエス", "anki": "アンキ", "deepl": "ディープエル",
    "google": "グーグル", "snipping": "スニッピング", "media player": "メディアプレーヤー",
    "gimp": "ギンプ", "vlc": "ブイエルシー", "libreoffice": "リブレオフィス",
    "blender": "ブレンダー", "inkscape": "インクスケープ", "krita": "クリタ",
    "obsidian": "オブシディアン", "calibre": "キャリバー", "handbrake": "ハンドブレーキ",
    "kdenlive": "ケーデンライブ", "shotcut": "ショットカット",
    "openshot": "オープンショット", "stellarium": "ステラリウム",
    "freecad": "フリーキャド", "kicad": "キキャド", "arduino": "アルドゥイーノ",
    "python": "パイソン", "scratch": "スクラッチ", "zip": "ジップ",
    "pdf": "ピーディーエフ", "dvd": "ディーブイディー", "cd": "シーディー",
    "usb": "ユーエスビー", "wi-fi": "ワイファイ", "mp3": "エムピースリー",
    "youtube": "ユーチューブ", "ocr": "オーシーアール",
    # よく使う漢字の言葉（ひらがなで打っても見つかるように）
    "動画": "どうが", "編集": "へんしゅう", "写真": "しゃしん", "画像": "がぞう",
    "音楽": "おんがく", "録画": "ろくが", "録音": "ろくおん", "再生": "さいせい",
    "変換": "へんかん", "文書": "ぶんしょ", "表計算": "ひょうけいさん",
    "電卓": "でんたく", "計算": "けいさん", "絵": "え", "地図": "ちず",
    "星": "ほし", "宇宙": "うちゅう", "勉強": "べんきょう", "暗記": "あんき",
    "翻訳": "ほんやく", "辞書": "じしょ", "圧縮": "あっしゅく", "解凍": "かいとう",
    "日本語": "にほんご", "入力": "にゅうりょく", "家計簿": "かけいぼ",
    "予定": "よてい", "印刷": "いんさつ", "天気": "てんき", "時計": "とけい",
    "地球": "ちきゅう", "電子書籍": "でんししょせき", "手書き": "てがき",
    "通話": "つうわ", "会議": "かいぎ", "配信": "はいしん", "作曲": "さっきょく",
    "楽譜": "がくふ", "掃除": "そうじ", "容量": "ようりょう", "設計": "せっけい",
    "図面": "ずめん", "将棋": "しょうぎ", "囲碁": "いご", "麻雀": "まーじゃん",
    "自作": "じさく", "読み取り": "よみとり", "文字": "もじ", "字幕": "じまく",
}


def norm(text):
    """全角・半角、大文字・小文字、カタカナ・ひらがなの違いをなくす。"""
    t = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in t)


def search_text(app, purposes):
    raw = " ".join([app["name"], app["desc"], app.get("keywords", ""),
                    " ".join(app.get("windows", []))] +
                   [p["label"] for p in purposes if p["id"] in app["purposes"]])
    low = raw.lower()
    extra = [r for k, r in READINGS.items() if k in low]
    return norm(raw + " " + " ".join(extra))


def search_hit(app, purposes, words):
    hay = search_text(app, purposes)
    return all(norm(w) in hay for w in words)


# ------------------------------------------- 自作ソフト（GitHub）の新しい版を調べる
LATEST_TTL = 3600     # 1時間は調べた結果を使い回す（GitHub に何度も聞かないため）


def installed_versions():
    out = run(["dpkg-query", "-W", "-f=${Package} ${Version}\n"])
    return dict(l.split(" ", 1) for l in out.splitlines() if " " in l)


def version_newer(new, old):
    """new が old より新しいか。"""
    if not new or not old or new == old:
        return False
    if shutil.which("dpkg"):
        try:
            return subprocess.run(["dpkg", "--compare-versions", new, "gt", old],
                                  timeout=10).returncode == 0
        except Exception:
            pass

    def key(v):
        return [int(x) if x.isdigit() else x for x in re.split(r"[.\-+~]", v)]
    try:
        return key(new) > key(old)
    except TypeError:
        return new > old


def latest_github_version(repo):
    """最新リリースのタグ名から版を調べる（API を使わないので回数制限にかからない）。"""
    req = urllib.request.Request(f"https://github.com/{repo}/releases/latest",
                                 headers=UA, method="HEAD")
    with urllib.request.urlopen(req, timeout=20) as r:
        tag = r.geturl().rstrip("/").rsplit("/", 1)[1]
    if tag in ("releases", "latest"):
        return ""
    return tag[1:] if tag[:1] in "vV" else tag


def github_updates(apps, force=False):
    """入っている自作ソフトのうち、新しい版があるもの: {pkg: (今の版, 新しい版)}"""
    path = os.path.join(CACHE_DIR, "latest.json")
    try:
        with open(path, encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    now = time.time()
    vers = installed_versions()
    found = {}
    for app in apps:
        if app["kind"] != "github" or app["pkg"] not in vers:
            continue
        c = cache.get(app["repo"])
        if force or not c or now - c.get("t", 0) > LATEST_TTL:
            try:
                c = {"v": latest_github_version(app["repo"]), "t": now}
            except Exception:
                continue
            cache[app["repo"]] = c
        cur = vers[app["pkg"]]
        if version_newer(c["v"], cur):
            found[app["pkg"]] = (cur, c["v"])
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except Exception:
        pass
    return found


KIND_LABEL = {"apt": "Ubuntu 公式", "snap": "Snap Store",
              "flatpak": "Flathub", "github": "作者の GitHub"}


# ====================================================================== 画面
SUB_COLOR = "#5f6368"   # 補足の文字（白でも黒っぽい背景でも読める濃さ）
ORDER = {"かんたん": 0, "ふつう": 1, "上級者向け": 2}
BTN_GREEN = ("QPushButton { background: #2e7d32; color: white; font-weight: bold;"
             " padding: 6px 18px; border-radius: 6px; }"
             "QPushButton:disabled { background: #9e9e9e; }")


BTN_BLUE = ("QPushButton { background: #1565c0; color: white; font-weight: bold;"
            " padding: 6px 18px; border-radius: 6px; }"
            "QPushButton:disabled { background: #9e9e9e; }")


def level_badge(lv):
    b = QLabel(lv)
    b.setStyleSheet(f"color: white; background: {LEVEL_COLOR.get(lv, '#777')};"
                    " border-radius: 8px; padding: 1px 8px; font-size: 11px;")
    return b


class AppCard(QFrame):
    def __init__(self, win, app):
        super().__init__()
        self.win, self.app = win, app
        self.setObjectName("card")
        self.setStyleSheet(
            "#card { background: palette(base); border: 1px solid palette(mid);"
            " border-radius: 10px; }")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 10, 12, 10)
        self.icon = QLabel()
        self.icon.setFixedSize(52, 52)
        h.addWidget(self.icon, 0, Qt.AlignTop)

        v = QVBoxLayout()
        top = QHBoxLayout()
        title = QLabel(f"<b style='font-size:15px'>{html.escape(app['name'])}</b>")
        top.addWidget(title)
        if app.get("level"):
            top.addWidget(level_badge(app["level"]))
        top.addStretch(1)
        self.btn_fav = QPushButton()
        self.btn_fav.setFlat(True)
        self.btn_fav.setCursor(Qt.PointingHandCursor)
        self.btn_fav.clicked.connect(lambda: win.toggle_favorite(app))
        top.addWidget(self.btn_fav)
        v.addLayout(top)
        desc = QLabel(app["desc"])
        desc.setWordWrap(True)
        v.addWidget(desc)
        if app.get("windows"):
            w = QLabel("🪟 Windows の " + "・".join(app["windows"]) + " の代わりに")
            w.setStyleSheet(f"color: {SUB_COLOR};")
            w.setWordWrap(True)
            v.addWidget(w)
        if app["kind"] == "github":
            gh = QLabel(f"🧩 作者が GitHub で公開している自作ソフトです（{app['repo']}）")
            gh.setStyleSheet(f"color: {SUB_COLOR};")
            gh.setWordWrap(True)
            v.addWidget(gh)
        self.status = QLabel()
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setMaximumHeight(8)
        self.busy.setTextVisible(False)
        self.busy.hide()
        v.addWidget(self.busy)
        h.addLayout(v, 1)

        b = QVBoxLayout()
        self.btn_install = QPushButton("入れる")
        self.btn_open = QPushButton("開く")
        self.btn_remove = QPushButton("消す")
        self.btn_update = QPushButton("新しくする")
        self.btn_detail = QPushButton("くわしく")
        self.btn_update.setStyleSheet(BTN_BLUE)
        self.btn_install.setStyleSheet(BTN_GREEN)
        self.btn_open.setStyleSheet("QPushButton { padding: 6px 18px; }")
        self.btn_install.clicked.connect(lambda: win.request("install", [app]))
        self.btn_open.clicked.connect(lambda: win.launch(app))
        self.btn_remove.clicked.connect(lambda: win.request("remove", [app]))
        self.btn_update.clicked.connect(lambda: win.request("install", [app]))
        self.btn_detail.clicked.connect(lambda: win.show_detail(app))
        for x in (self.btn_install, self.btn_update, self.btn_open,
                  self.btn_remove, self.btn_detail):
            x.setCursor(Qt.PointingHandCursor)
            b.addWidget(x)
        b.addStretch(1)
        h.addLayout(b)
        self.refresh()

    def refresh(self):
        app, win = self.app, self.win
        fav = win.is_favorite(app)
        self.btn_fav.setText("★ お気に入り" if fav else "☆ お気に入りに入れる")
        self.btn_fav.setStyleSheet("QPushButton { color: %s; border: none;"
                                   " padding: 2px 6px; }" %
                                   ("#ef6c00" if fav else SUB_COLOR))
        inst = is_installed(app, win.state)
        path = desktop_file(app) if inst else ""
        self.icon.setPixmap(make_icon(app, path))
        job = win.job_of(app)
        if job:
            self.busy.show()
            self.status.setText("⏳ " + job)
            self.status.setStyleSheet("color: #1565c0;")
        else:
            self.busy.hide()
            msg = win.messages.get(app["pkg"])
            if msg:
                self.status.setText(msg[0])
                self.status.setStyleSheet(f"color: {msg[1]};")
            elif inst and app["pkg"] in win.updates:
                cur, new = win.updates[app["pkg"]]
                self.status.setText(f"🆕 新しい版があります（{cur} → {new}）")
                self.status.setStyleSheet("color: #1565c0; font-weight: bold;")
            elif inst:
                self.status.setText("✅ 入っています")
                self.status.setStyleSheet("color: #2e7d32;")
            else:
                self.status.setText("")
        self.status.setVisible(bool(self.status.text()))
        busy = bool(job)
        self.btn_install.setVisible(not inst)
        self.btn_install.setEnabled(not busy)
        self.btn_open.setVisible(inst and not app.get("nolaunch"))
        self.btn_open.setEnabled(bool(path) and not busy)
        self.btn_remove.setVisible(inst)
        self.btn_remove.setEnabled(not busy)
        self.btn_update.setVisible(inst and app["pkg"] in win.updates)
        self.btn_update.setEnabled(not busy)


class InfoWorker(QObject):
    """くわしい情報と画面写真を、裏で取ってくる（閉じるときに待たなくてよい）。"""
    info = Signal(object)
    image = Signal(int, str)

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.stop = False

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        info = app_info(self.app)
        if self.stop:
            return
        self.info.emit(info)
        for i, url in enumerate(info.get("shots") or []):
            if self.stop:
                return
            try:
                self.image.emit(i, cached_image(url))
            except Exception:
                self.image.emit(i, "")


class UpdateChecker(QObject):
    done = Signal(object)

    def __init__(self, apps, force=False):
        super().__init__()
        self.apps, self.force = apps, force

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        try:
            self.done.emit(github_updates(self.apps, self.force))
        except Exception:
            self.done.emit(None)


class DetailDialog(QDialog):
    def __init__(self, win, app):
        super().__init__(win)
        self.win, self.app = win, app
        self.setWindowTitle(f"{app['name']} ― くわしく")
        self.resize(860, 760)
        self.shots, self.paths, self.index = [], {}, 0
        v = QVBoxLayout(self)

        self.card = AppCard(win, app)
        self.card.btn_detail.hide()
        win.extra_cards.append(self.card)
        v.addWidget(self.card)

        src = QLabel(f"入手先：{KIND_LABEL.get(app['kind'], app['kind'])}"
                     f"（{html.escape(app.get('repo') or app['pkg'])}）")
        src.setStyleSheet(f"color: {SUB_COLOR};")
        v.addWidget(src)

        # 画面写真
        self.pic = QLabel("画面写真を探しています…")
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setMinimumHeight(380)
        self.pic.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.pic.setStyleSheet("background: palette(alternate-base);"
                               " border-radius: 8px;")
        v.addWidget(self.pic, 3)
        nav = QHBoxLayout()
        self.btn_prev = QPushButton("◀ 前")
        self.btn_next = QPushButton("次 ▶")
        self.counter = QLabel()
        self.counter.setAlignment(Qt.AlignCenter)
        self.btn_prev.clicked.connect(lambda: self.show_shot(self.index - 1))
        self.btn_next.clicked.connect(lambda: self.show_shot(self.index + 1))
        nav.addWidget(self.btn_prev)
        nav.addWidget(self.counter, 1)
        nav.addWidget(self.btn_next)
        v.addLayout(nav)
        self.btn_prev.setEnabled(False)
        self.btn_next.setEnabled(False)

        # 公式の説明
        self.desc = QLabel("説明を探しています…")
        self.desc.setWordWrap(True)
        self.desc.setTextFormat(Qt.RichText)
        self.desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setWidget(self.desc)
        v.addWidget(sc, 2)

        bb = QHBoxLayout()
        self.btn_home = QPushButton("🌐 GitHub のページを開く" if app["kind"] == "github"
                                    else "🌐 公式サイトを開く")
        self.btn_home.setEnabled(False)
        self.btn_home.clicked.connect(self.open_home)
        bb.addWidget(self.btn_home)
        bb.addStretch(1)
        close = QPushButton("閉じる")
        close.clicked.connect(self.accept)
        bb.addWidget(close)
        v.addLayout(bb)

        self.homepage = ""
        self.worker = InfoWorker(app)
        self.worker.info.connect(self.on_info)
        self.worker.image.connect(self.on_image)
        win.start_worker(self.worker)

    def on_info(self, info):
        parts = []
        if info.get("summary"):
            parts.append(f"<p><b>{html.escape(info['summary'])}</b></p>")
        if info.get("description"):
            if not has_japanese(info["description"]):
                parts.append("<p style='color:gray'>（作者による説明です。"
                             "英語のことがあります）</p>")
            parts.append(info["description"])
        self.desc.setText("".join(parts) or
                          "<p>くわしい説明は見つかりませんでした。</p>")
        self.homepage = info.get("homepage") or ""
        self.btn_home.setEnabled(bool(self.homepage))
        self.shots = info.get("shots") or []
        if not self.shots:
            self.pic.setText("画面写真は見つかりませんでした。\n"
                             "（インターネットにつながっていないときも、こうなります）" +
                             ("\n\n" + info["error"] if info.get("error") else ""))
        else:
            self.pic.setText("画面写真を読み込んでいます…")
            self.update_nav()

    def on_image(self, i, path):
        self.paths[i] = path
        if i == self.index:
            self.show_shot(i)

    def show_shot(self, i):
        if not self.shots:
            return
        self.index = max(0, min(i, len(self.shots) - 1))
        path = self.paths.get(self.index)
        if path is None:
            self.pic.setText("画面写真を読み込んでいます…")
        elif not path:
            self.pic.setText("この画面写真は読み込めませんでした。")
        else:
            pm = QPixmap(path)
            if pm.isNull():
                self.pic.setText("この画面写真は表示できませんでした。")
            else:
                self.pic.setPixmap(pm.scaled(
                    self.pic.size() - QSize(16, 16),
                    Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.update_nav()

    def update_nav(self):
        n = len(self.shots)
        self.counter.setText(f"{self.index + 1} / {n}" if n else "")
        self.btn_prev.setEnabled(self.index > 0)
        self.btn_next.setEnabled(self.index < n - 1)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.paths.get(self.index):
            self.show_shot(self.index)

    def open_home(self):
        if self.homepage:
            QDesktopServices.openUrl(QUrl(self.homepage))

    def done(self, r):
        self.worker.stop = True
        if self.card in self.win.extra_cards:
            self.win.extra_cards.remove(self.card)
        super().done(r)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION} ― やりたいことからソフトを見つける")
        self.resize(1080, 760)
        with open(CATALOG_PATH, encoding="utf-8") as f:
            cat = json.load(f)
        self.purposes = cat["purposes"]
        self.apps = cat["apps"]
        self.by_name = {a["name"]: a for a in self.apps}
        self.sets = cat.get("sets", [])
        self.favorites = load_favorites()
        self.state = installed_state()
        self.cards = {}
        self.extra_cards = []    # くわしく画面の中のカード
        self.queue = []          # [{"action":…, "apps":[…]}]
        self.current = None
        self.proc = None
        self.log_text = ""
        self.logs = {}           # 名前 -> 最後の記録
        self.messages = {}       # pkg -> (文, 色)
        self.updates = {}        # pkg -> (今の版, 新しい版)  自作ソフトの新しい版
        self.announced = set()   # もう知らせた新しい版
        self.checker = None
        self._build_ui()
        self.show_home()
        QTimer.singleShot(1500, self.check_updates)
        WANTED_APT.update(a["pkg"] for a in self.apps if a["kind"] == "apt")
        threading.Thread(target=build_apt_index, args=(set(WANTED_APT),),
                         daemon=True).start()

    # ---- 画面づくり
    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "🔍 やりたいこと・ソフトの名前で探す（ひらがなでも OK　例：どうが　しゃしん　えくせる　ぺいんと）")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(36)
        f = self.search.font()
        f.setPointSize(f.pointSize() + 2)
        self.search.setFont(f)
        self.search.textChanged.connect(self.on_search)
        top.addWidget(self.search, 1)
        root.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        self.nav = QListWidget()
        self.nav.setMaximumWidth(270)
        f = self.nav.font()
        f.setPointSize(f.pointSize() + 1)
        self.nav.setFont(f)
        for key, label in (("home", "🏠 はじめに"),
                           ("sets", "📦 おすすめセット"),
                           ("windows", "🪟 Windows のあれの代わり"),
                           ("favorites", "⭐ お気に入り"),
                           ("installed", "✅ 入れたソフト・更新"),
                           ("-", "── やりたいこと ──")):
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, key)
            if key == "-":
                it.setFlags(Qt.NoItemFlags)
            self.nav.addItem(it)
        for p in self.purposes:
            it = QListWidgetItem(f"{p['icon']} {p['label']}")
            it.setData(Qt.UserRole, "p:" + p["id"])
            self.nav.addItem(it)
        self.nav.currentItemChanged.connect(self.on_nav)
        split.addWidget(self.nav)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        head.addWidget(self.heading, 1)
        self.head_btn = QPushButton()
        self.head_btn.setStyleSheet(BTN_GREEN)
        self.head_btn.setCursor(Qt.PointingHandCursor)
        self.head_btn.hide()
        self.head_btn.clicked.connect(lambda: self.head_action and self.head_action())
        self.head_action = None
        head.addWidget(self.head_btn, 0, Qt.AlignBottom)
        rv.addLayout(head)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        rv.addWidget(self.scroll, 1)
        split.addWidget(right)
        split.setSizes([260, 820])
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.footer = QLabel("入れたいソフトの「入れる」を押すだけです。"
                             "パスワードを聞かれたら、パソコンにログインするときの"
                             "パスワードを入れてください。")
        self.footer.setWordWrap(True)
        bottom.addWidget(self.footer, 1)
        b = QPushButton("詳しい記録")
        b.clicked.connect(self.show_log)
        bottom.addWidget(b)
        root.addLayout(bottom)
        self.setCentralWidget(central)

    def _set_page(self, heading, widget, button=None, action=None):
        self.heading.setText(heading)
        self.scroll.setWidget(widget)
        self.page_button = button
        self.head_action = action
        self._update_head_button()

    def _update_head_button(self):
        btn = getattr(self, "page_button", None)
        label = btn() if callable(btn) else btn
        self.head_btn.setVisible(bool(label))
        if label:
            self.head_btn.setText(label)
            self.head_btn.setEnabled(not self.is_busy_update())

    def _card_list(self, apps, empty="見つかりませんでした。"):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(8)
        self.cards = {}
        if not apps:
            lab = QLabel(empty)
            lab.setWordWrap(True)
            v.addWidget(lab)
        for app in apps:
            c = AppCard(self, app)
            self.cards[app["pkg"]] = c
            v.addWidget(c)
        v.addStretch(1)
        return w

    # ---- ページ
    def show_home(self):
        w = QWidget()
        g = QGridLayout(w)
        g.setSpacing(10)
        intro = QLabel(
            "<h2>どんなことをしたいですか？</h2>"
            "やりたいことを押すと、合うソフトが出てきます。<br>"
            "はじめての人は、左の「📦 おすすめセット」でまとめて入れるのがおすすめです。"
            "Windows で使っていたソフトの代わりを探すなら"
            "「🪟 Windows のあれの代わり」を押してください。")
        intro.setWordWrap(True)
        g.addWidget(intro, 0, 0, 1, 2)
        for i, p in enumerate(self.purposes):
            n = sum(1 for a in self.apps if p["id"] in a["purposes"])
            btn = QPushButton(f"{p['icon']}  {p['label']}　（{n}）")
            btn.setMinimumHeight(56)
            btn.setStyleSheet("QPushButton { text-align: left; padding: 8px 16px;"
                              " font-size: 15px; }")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, pid=p["id"]: self.select_nav("p:" + pid))
            g.addWidget(btn, 1 + i // 2, i % 2)
        g.setRowStretch(2 + len(self.purposes) // 2, 1)
        self.cards = {}
        self._set_page("", w)

    def show_purpose(self, pid):
        p = next(x for x in self.purposes if x["id"] == pid)
        apps = [a for a in self.apps if pid in a["purposes"]]
        apps.sort(key=lambda a: ORDER.get(a.get("level"), 9))
        self._set_page(f"<h2>{p['icon']} {p['label']}</h2>"
                       "かんたんなものから順に並んでいます。", self._card_list(apps))

    def show_windows(self):
        apps = [a for a in self.apps if a.get("windows")]
        apps.sort(key=lambda a: a["windows"][0])
        self._set_page("<h2>🪟 Windows のあれの代わり</h2>"
                       "Windows で使っていたソフトの名前で探せます。"
                       "上の検索欄に「Excel」「ペイント」などと入れても見つかります。",
                       self._card_list(apps))

    def show_installed(self):
        apps = [a for a in self.apps if is_installed(a, self.state)]
        apps.sort(key=lambda a: (a["pkg"] not in self.updates,))
        n = len(self.outdated_apps())
        note = (f"<br><b style='color:#1565c0'>🆕 作者の自作ソフト {n} 本に"
                "新しい版があります。</b>「まとめて更新」で一緒に新しくなります。"
                if n else "")
        self._set_page("<h2>✅ 入れたソフト・更新</h2>みつけ窓の一覧にあるソフトのうち、"
                       "このパソコンに入っているものです。<br>"
                       "右の「まとめて更新」で、パソコンの中のソフトを"
                       "（みつけ窓で入れていないものも）全部新しくできます。" + note,
                       self._card_list(apps, "まだ入っていません。"),
                       "🔄 まとめて更新", self.request_update)

    def fav_apps(self):
        return [self.by_name[n] for n in self.favorites if n in self.by_name]

    def show_favorites(self):
        apps = self.fav_apps()

        def label():
            n = sum(1 for a in self.fav_apps() if not is_installed(a, self.state))
            return f"📥 まだ入れていない {n} 本をまとめて入れる" if n else ""
        self._set_page("<h2>⭐ お気に入り</h2>"
                       "気になるソフトの「☆ お気に入りに入れる」を押すと、ここに並びます。"
                       "「あとで入れる」メモとしても使えます。",
                       self._card_list(apps, "まだありません。ソフトの右上の"
                                       "「☆ お気に入りに入れる」を押してみてください。"),
                       label, lambda: self.request_many(
                           [a for a in self.fav_apps()
                            if not is_installed(a, self.state)], "お気に入り"))

    def show_sets(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        self.cards = {}
        self.set_buttons = []
        for st in self.sets:
            box = QFrame()
            box.setObjectName("set")
            box.setStyleSheet("#set { background: palette(base); border: 1px solid"
                              " palette(mid); border-radius: 10px; }")
            bv = QVBoxLayout(box)
            hh = QHBoxLayout()
            t = QLabel(f"<b style='font-size:16px'>{st['icon']} "
                       f"{html.escape(st['label'])}</b>")
            hh.addWidget(t, 1)
            btn = QPushButton()
            btn.setStyleSheet(BTN_GREEN)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, s=st: self.request_set(s))
            hh.addWidget(btn)
            bv.addLayout(hh)
            d = QLabel(st["desc"])
            d.setWordWrap(True)
            bv.addWidget(d)
            names = QLabel()
            names.setWordWrap(True)
            apps = [self.by_name[n] for n in st["apps"] if n in self.by_name]
            names.linkActivated.connect(
                lambda link, apps=apps: self.show_detail(apps[int(link)]))
            bv.addWidget(names)
            self.set_buttons.append((st, btn, names))
            v.addWidget(box)
        v.addStretch(1)
        self._refresh_sets()
        self._set_page("<h2>📦 おすすめセット</h2>"
                       "目的に合ったソフトを、ボタン1つでまとめて入れられます。"
                       "パスワードは最初に1回入れるだけです。"
                       "ソフトの名前を押すと、くわしい説明が見られます。", w)

    def _refresh_sets(self):
        for st, btn, names in getattr(self, "set_buttons", []):
            apps = [self.by_name[n] for n in st["apps"] if n in self.by_name]
            todo = [a for a in apps if not is_installed(a, self.state)]
            busy = any(self.job_of(a) for a in apps)
            names.setText("　".join(
                ("✅ " if is_installed(a, self.state) else "・") +
                f"<a href='{i}'>{html.escape(a['name'])}</a>"
                for i, a in enumerate(apps)))
            if busy:
                btn.setText("⏳ 入れています…")
                btn.setEnabled(False)
            elif todo:
                btn.setText(f"まとめて入れる（{len(todo)} 本）")
                btn.setEnabled(True)
            else:
                btn.setText("✅ 全部入っています")
                btn.setEnabled(False)

    def on_search(self, text):
        words = norm(text).split()
        if not words:
            item = self.nav.currentItem()
            self.on_nav(item, None)
            return

        apps = [a for a in self.apps if search_hit(a, self.purposes, words)]
        self._set_page(f"<h2>🔍 「{html.escape(text.strip())}」の検索結果"
                       f"（{len(apps)} 件）</h2>",
                       self._card_list(apps, "見つかりませんでした。"
                                       "ほかの言葉（例：「動画」「写真」「メモ」）"
                                       "でも探してみてください。"))

    def select_nav(self, key):
        for i in range(self.nav.count()):
            if self.nav.item(i).data(Qt.UserRole) == key:
                self.nav.setCurrentRow(i)
                return

    def on_nav(self, item, _prev):
        if self.search.text().strip() and _prev is not None:
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
        self.set_buttons = []
        key = item.data(Qt.UserRole) if item else "home"
        if key == "home":
            self.show_home()
        elif key == "sets":
            self.show_sets()
        elif key == "windows":
            self.show_windows()
        elif key == "favorites":
            self.show_favorites()
        elif key == "installed":
            self.show_installed()
        elif key and key.startswith("p:"):
            self.show_purpose(key[2:])

    # ---- お気に入り
    def is_favorite(self, app):
        return app["name"] in self.favorites

    def toggle_favorite(self, app):
        if app["name"] in self.favorites:
            self.favorites.remove(app["name"])
            self.footer.setText(f"「{app['name']}」をお気に入りから外しました。")
        else:
            self.favorites.append(app["name"])
            self.footer.setText(f"「{app['name']}」をお気に入りに入れました。"
                                "左の「⭐ お気に入り」で見られます。")
        save_favorites(self.favorites)
        item = self.nav.currentItem()
        if (item and item.data(Qt.UserRole) == "favorites"
                and not self.search.text().strip()):
            self.show_favorites()
        self.refresh_all()

    # ---- くわしく
    def show_detail(self, app):
        DetailDialog(self, app).exec()

    def start_worker(self, w):
        w.start()

    def check_updates(self, force=False):
        """入っている自作ソフトに新しい版があるか、裏で調べる。"""
        if self.checker is not None:
            return
        self.checker = UpdateChecker(self.apps, force)
        self.checker.done.connect(self.on_updates)
        self.checker.start()

    def on_updates(self, found):
        self.checker = None
        if found is None:
            return
        new = set(found) - set(self.updates) - self.announced
        self.updates = found
        self.announced |= set(found)
        if new and not self.current:
            names = [a["name"] for a in self.apps if a["pkg"] in new]
            self.footer.setText("🆕 作者の自作ソフトに新しい版があります："
                                + "・".join(names) +
                                "（「✅ 入れたソフト・更新」から新しくできます）")
        item = self.nav.currentItem()
        if item and item.data(Qt.UserRole) == "installed" \
                and not self.search.text().strip():
            self.show_installed()
        self.refresh_all()

    def outdated_apps(self):
        return [a for a in self.apps if a["pkg"] in self.updates
                and is_installed(a, self.state)]

    # ---- 操作
    def all_jobs(self):
        return ([self.current] if self.current else []) + self.queue

    def is_busy_update(self):
        return any(j["action"] == "update" for j in self.all_jobs())

    def job_of(self, app):
        if self.current and any(a["pkg"] == app["pkg"] for a in self.current["apps"]):
            word = "入れています…" if self.current["action"] == "install" else "消しています…"
            if len(self.current["apps"]) > 1:
                word = "まとめて" + word
            return word + "（パスワードを聞かれたら入力してください）"
        for job in self.queue:
            if any(a["pkg"] == app["pkg"] for a in job["apps"]):
                return "順番を待っています…"
        return ""

    def refresh_all(self):
        for c in list(self.cards.values()) + self.extra_cards:
            c.refresh()
        self._refresh_sets()
        self._update_head_button()

    def request(self, action, apps):
        app = apps[0]
        if self.job_of(app):
            return
        if action == "remove":
            ans = QMessageBox.question(
                self, APP_NAME, f"「{app['name']}」を消しますか？\n"
                "（作ったファイルは消えません）")
            if ans != QMessageBox.Yes:
                return
        elif app.get("level") == "上級者向け" and not is_installed(app, self.state):
            ans = QMessageBox.question(
                self, APP_NAME, f"「{app['name']}」は上級者向けのソフトです。"
                "入れてもよろしいですか？")
            if ans != QMessageBox.Yes:
                return
        self.enqueue({"action": action, "apps": [app]})

    def request_many(self, apps, title):
        apps = [a for a in apps if not is_installed(a, self.state)
                and not self.job_of(a)]
        if not apps:
            return
        hard = [a["name"] for a in apps if a.get("level") == "上級者向け"]
        text = (f"「{title}」の次の {len(apps)} 本を入れます。\n\n" +
                "\n".join("・" + a["name"] for a in apps) +
                "\n\nパスワードは最初に1回だけ聞かれます。"
                "数が多いと、終わるまで数分〜数十分かかります。")
        if hard:
            text += "\n\n上級者向けのものも入っています：" + "・".join(hard)
        ans = QMessageBox.question(self, APP_NAME, text + "\n\nよろしいですか？")
        if ans != QMessageBox.Yes:
            return
        self.enqueue({"action": "install", "apps": apps, "title": title})

    def request_set(self, st):
        self.request_many([self.by_name[n] for n in st["apps"] if n in self.by_name],
                          st["label"])

    def request_update(self):
        if self.is_busy_update():
            return
        ans = QMessageBox.question(
            self, APP_NAME, "パソコンの中のソフトを全部、新しい版にします。\n"
            "（Ubuntu 公式・Snap・Flatpak のすべて。みつけ窓で入れていないものも"
            "含みます）" +
            ("\n作者の自作ソフト（" + "・".join(a["name"] for a in self.outdated_apps())
             + "）も新しくします。" if self.outdated_apps() else "") +
            "\n\n数分〜数十分かかることがあります。"
            "途中でパソコンの電源を切らないでください。\n\nよろしいですか？")
        if ans != QMessageBox.Yes:
            return
        self.enqueue({"action": "update", "apps": self.outdated_apps()})

    def enqueue(self, job):
        for a in job["apps"]:
            self.messages.pop(a["pkg"], None)
        self.queue.append(job)
        self.refresh_all()
        self.next_job()

    def next_job(self):
        if self.current or not self.queue:
            return
        if shutil.which("pkexec") is None:
            QMessageBox.critical(self, APP_NAME, "pkexec が見つかりません。")
            self.queue.clear()
            return
        self.current = self.queue.pop(0)
        job = self.current
        self.log_text = ""
        self.refresh_all()
        if job["action"] == "update":
            self.footer.setText("🔄 パソコンのソフトをまとめて更新しています…"
                                "（パスワードを聞かれたら入力してください）")
        elif len(job["apps"]) > 1:
            self.footer.setText(f"「{job.get('title', '')}」の {len(job['apps'])} 本を"
                                "まとめて入れています…")
        else:
            self.footer.setText(f"「{job['apps'][0]['name']}」を" +
                                ("入れています…" if job["action"] == "install"
                                 else "消しています…"))
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.on_output)
        self.proc.finished.connect(self.on_finished)
        self.proc.start("pkexec", helper_args(job["action"], job["apps"]))

    def on_output(self):
        self.log_text += bytes(self.proc.readAllStandardOutput()).decode(
            "utf-8", errors="replace")
        if self.current and self.current["action"] != "remove":
            m = re.findall(r"^##BEGIN (.+)$", self.log_text, re.M)
            if m and len(self.current["apps"]) > 1:
                done = len(m) - 1
                self.footer.setText(
                    f"「{self.current.get('title', '')}」をまとめて入れています… "
                    f"（{done + 1} / {len(self.current['apps'])} 本目）")

    def on_finished(self, code, _status):
        self.on_output()
        job, self.current = self.current, None
        log = self.log_text
        parts = split_log(log)
        results = step_results(log)
        self.state = installed_state()
        cancelled = code in (126, 127) and "##RESULT" not in log

        if job["action"] == "update":
            self.logs["まとめて更新"] = log
            if cancelled:
                what, todo = explain_error(log, code)
                self.footer.setText(f"更新できませんでした。{what}")
                QMessageBox.information(self, APP_NAME, f"{what}\n{todo}")
            else:
                ng = [label for key, label in UPDATE_PARTS
                      if results.get(key) is False]
                for app in job["apps"]:
                    self.logs[app["name"]] = parts.get(app["pkg"], log)
                    if results.get(app["pkg"]):
                        self.updates.pop(app["pkg"], None)
                        self.messages[app["pkg"]] = ("🎉 新しい版にしました。", "#2e7d32")
                    else:
                        ng.append(app["name"])
                if not ng:
                    self.footer.setText("🎉 パソコンのソフトを全部新しくしました。")
                    QMessageBox.information(
                        self, APP_NAME, "🎉 更新が終わりました。\n"
                        "使っているソフトは、一度閉じて開き直すと新しい版になります。")
                else:
                    what, todo = explain_error(
                        "".join(parts.get(k, "") for k in
                                [k for k, _lb in UPDATE_PARTS] +
                                [a["pkg"] for a in job["apps"]]
                                if results.get(k) is False), code)
                    self.footer.setText("一部のソフトを更新できませんでした。")
                    QMessageBox.warning(
                        self, APP_NAME, "次のものを更新できませんでした：\n" +
                        "\n".join("・" + x for x in ng) + f"\n\n{what}\n{todo}")
            self.refresh_all()
            self.check_updates()
            self.next_job()
            return

        ok_names, ng_names, last_what = [], [], ""
        for app in job["apps"]:
            self.logs[app["name"]] = parts.get(app["pkg"], log)
            upgrading = app["pkg"] in self.updates
            if job["action"] == "install":
                if app["pkg"] in results:
                    ok = results[app["pkg"]]
                else:
                    ok = is_installed(app, self.state) and not upgrading
            else:
                ok = not is_installed(app, self.state)
            if ok:
                ok_names.append(app["name"])
                if job["action"] == "install" and upgrading:
                    self.updates.pop(app["pkg"], None)
                    self.messages[app["pkg"]] = ("🎉 新しい版にしました。", "#2e7d32")
                elif job["action"] == "install":
                    note = ""
                    if app.get("after") in AFTER:
                        note = "\n" + AFTER[app["after"]]()
                    self.messages[app["pkg"]] = (
                        "🎉 入りました！" + ("「開く」で使い始められます。"
                                         if not app.get("nolaunch") else "") + note,
                        "#2e7d32")
                else:
                    self.messages[app["pkg"]] = ("🗑️ 消しました。", "#555555")
            else:
                ng_names.append(app["name"])
                what, todo = explain_error(
                    log if cancelled else parts.get(app["pkg"], log), code)
                last_what = what
                head = "⚠️ " if job["action"] == "install" else "⚠️ 消せませんでした。"
                self.messages[app["pkg"]] = (f"{head}{what}\n{todo}", "#c62828")

        if len(job["apps"]) == 1:
            name = job["apps"][0]["name"]
            if job["action"] == "install":
                if ok_names:
                    self.footer.setText(
                        f"「{name}」を新しい版にしました。" if "新しい版" in
                        self.messages[job["apps"][0]["pkg"]][0] else
                        f"「{name}」が入りました。"
                        "アプリの一覧（画面左下のボタン）からも開けます。")
                else:
                    self.footer.setText(f"「{name}」を入れられませんでした。{last_what}")
            else:
                self.footer.setText(f"「{name}」を消しました。" if ok_names
                                    else f"「{name}」を消せませんでした。")
        else:
            msg = f"「{job.get('title', '')}」：{len(ok_names)} 本入りました。"
            if ng_names:
                msg += f"{len(ng_names)} 本は入れられませんでした（" + \
                    "・".join(ng_names) + "）。"
            self.footer.setText(msg)
            if cancelled:
                what, todo = explain_error(log, code)
                QMessageBox.information(self, APP_NAME, f"{what}\n{todo}")
            else:
                QMessageBox.information(
                    self, APP_NAME, ("🎉 " if not ng_names else "") + msg +
                    ("\n\nうまくいかなかったソフトは、カードに理由が出ています。"
                     if ng_names else ""))
        self.refresh_all()
        if any(a["kind"] == "github" for a in job["apps"]):
            self.check_updates()
        self.next_job()

    def launch(self, app):
        path = desktop_file(app)
        if not path:
            QMessageBox.information(self, APP_NAME,
                                    "開き方が見つかりませんでした。アプリの一覧から探してみてください。")
            return
        if shutil.which("gio"):
            QProcess.startDetached("gio", ["launch", path])
        elif shutil.which("gtk-launch"):
            QProcess.startDetached("gtk-launch", [os.path.basename(path)])
        self.footer.setText(f"「{app['name']}」を開いています…（少し時間がかかることがあります）")

    def show_log(self):
        d = QDialog(self)
        d.setWindowTitle("詳しい記録")
        v = QVBoxLayout(d)
        t = QPlainTextEdit()
        t.setReadOnly(True)
        if self.current:
            t.setPlainText(self.log_text)
        else:
            t.setPlainText("\n\n".join(f"===== {k} =====\n{v_}"
                                       for k, v_ in self.logs.items())
                           or "まだ記録はありません。")
        v.addWidget(t)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        d.resize(760, 480)
        d.exec()

    def closeEvent(self, ev):
        if self.current or self.queue:
            ans = QMessageBox.question(
                self, APP_NAME, "まだ作業中です。終わるまで待ったほうが安全です。\n"
                "それでも閉じますか？")
            if ans != QMessageBox.Yes:
                ev.ignore()
                return
        ev.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("mitsuke-mado")
    icon = os.path.join(HERE, "mitsuke-mado.svg")
    app.setWindowIcon(QIcon(icon) if os.path.exists(icon)
                      else QIcon.fromTheme("mitsuke-mado"))
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
