#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
みつけ窓 (Mitsuke-mado) v0.2.1
Ubuntu の初心者が、やりたいことからソフトを見つけて、
ボタン1つで入れたり・開いたり・消したりできるソフト。

License: MIT  (c) 2026 飯田顕治
"""

import ast
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from PySide6.QtCore import QProcess, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

APP_NAME = "みつけ窓"
APP_VERSION = "0.2.1"
HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(HERE, "catalog.json")
FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"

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
# GitHub の最新リリースから DEB を取ってくる（引数: リポジトリ パッケージ名 保存先）
GITHUB_FETCH = r"""
import json, re, sys, urllib.request, urllib.error
repo, pkg, dest = sys.argv[1:4]
UA = {"User-Agent": "mitsuke-mado"}
pat = re.compile(re.escape(pkg) + r"_[^/]*_(all|amd64)\.deb$")

def save(url):
    print("download:", url)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r, \
            open(dest + "/" + url.rsplit("/", 1)[1], "wb") as f:
        f.write(r.read())

def by_api():
    req = urllib.request.Request(
        "https://api.github.com/repos/%s/releases/latest" % repo, headers=UA)
    rel = json.load(urllib.request.urlopen(req, timeout=30))
    return [a["browser_download_url"] for a in rel.get("assets", [])
            if pat.match(a["name"])]

def by_page():
    # API の回数制限にかかったとき: 最新版のページからタグ名を調べて推測する
    req = urllib.request.Request(
        "https://github.com/%s/releases/latest" % repo, headers=UA)
    tag = urllib.request.urlopen(req, timeout=30).geturl().rsplit("/", 1)[1]
    if tag == "releases":
        return []
    ver = tag[1:] if tag[:1] in "vV" else tag
    base = "https://github.com/%s/releases/download/%s/" % (repo, tag)
    return [base + "%s_%s_%s.deb" % (pkg, ver, arch) for arch in ("all", "amd64")]

try:
    try:
        urls = by_api()
    except urllib.error.HTTPError as e:
        if e.code not in (403, 429):
            raise
        urls = by_page()
    for u in urls:
        try:
            save(u)
            sys.exit(0)
        except urllib.error.HTTPError:
            continue
    print("##NODEB"); sys.exit(1)
except urllib.error.HTTPError as e:
    print("##NODEB", e); sys.exit(1)
except urllib.error.URLError as e:
    print("Could not resolve:", e); sys.exit(1)
"""


def job_script(action, app):
    """root で実行する台本。最後に ##RESULT ok / ng を出す。"""
    q = shlex.quote
    kind, pkg = app["kind"], q(app["pkg"])
    lines = ["#!/bin/bash", "export DEBIAN_FRONTEND=noninteractive"]
    if action == "install":
        if kind == "apt":
            if app["pkg"] == "ubuntu-restricted-extras":
                lines.append("echo ttf-mscorefonts-installer "
                             "msttcorefonts/accepted-mscorefonts-eula select true"
                             " | debconf-set-selections")
            pkgs = " ".join(q(x) for x in [app["pkg"]] + app.get("extra", []))
            lines += ["apt-get update || true", f"apt-get install -y {pkgs}"]
        elif kind == "github":
            lines += ['d=$(mktemp -d)', 'chmod 755 "$d"',
                      f'python3 -c {q(GITHUB_FETCH)} {q(app["repo"])} {pkg} "$d"',
                      "apt-get update || true",
                      'apt-get install -y "$d"/*.deb']
        elif kind == "snap":
            lines.append(f"snap install {pkg}" +
                         (" --classic" if app.get("classic") else ""))
        elif kind == "flatpak":
            lines += ["command -v flatpak >/dev/null || "
                      "{ apt-get update && apt-get install -y flatpak; }",
                      f"flatpak remote-add --if-not-exists flathub {FLATHUB}",
                      f"flatpak install -y --noninteractive flathub {pkg}"]
    else:
        if kind in ("apt", "github"):
            lines.append(f"apt-get remove -y {pkg}")
        elif kind == "snap":
            lines.append(f"snap remove {pkg}")
        elif kind == "flatpak":
            lines.append(f"flatpak uninstall -y --noninteractive {pkg} || "
                         f"flatpak uninstall -y --noninteractive --user {pkg}")
    # 最後のコマンドの結果で判定
    body = lines[2:]
    out = lines[:2] + ["set -o pipefail", "run_all() {"] + \
        ["  " + l + " || return 1" for l in body] + ["}"]
    out += ["if run_all; then echo '##RESULT ok'; else echo '##RESULT ng'; fi"]
    return "\n".join(out) + "\n"


# ------------------------------------------------- エラーをやさしい言葉に
ERROR_RULES = [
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


# ====================================================================== 画面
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
        title = QLabel(f"<b style='font-size:15px'>{app['name']}</b>")
        top.addWidget(title)
        lv = app.get("level", "")
        if lv:
            badge = QLabel(lv)
            badge.setStyleSheet(
                f"color: white; background: {LEVEL_COLOR.get(lv, '#777')};"
                " border-radius: 8px; padding: 1px 8px; font-size: 11px;")
            top.addWidget(badge)
        top.addStretch(1)
        v.addLayout(top)
        desc = QLabel(app["desc"])
        desc.setWordWrap(True)
        v.addWidget(desc)
        if app.get("windows"):
            w = QLabel("🪟 Windows の " + "・".join(app["windows"]) + " の代わりに")
            w.setStyleSheet("color: palette(dark);")
            w.setWordWrap(True)
            v.addWidget(w)
        if app["kind"] == "github":
            gh = QLabel(f"🧩 作者が GitHub で公開している自作ソフトです（{app['repo']}）")
            gh.setStyleSheet("color: palette(dark);")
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
        self.btn_install.setStyleSheet(
            "QPushButton { background: #2e7d32; color: white; font-weight: bold;"
            " padding: 6px 18px; border-radius: 6px; }"
            "QPushButton:disabled { background: #9e9e9e; }")
        self.btn_open.setStyleSheet("QPushButton { padding: 6px 18px; }")
        self.btn_install.clicked.connect(lambda: win.request("install", app))
        self.btn_open.clicked.connect(lambda: win.launch(app))
        self.btn_remove.clicked.connect(lambda: win.request("remove", app))
        for x in (self.btn_install, self.btn_open, self.btn_remove):
            x.setCursor(Qt.PointingHandCursor)
            b.addWidget(x)
        b.addStretch(1)
        h.addLayout(b)
        self.refresh()

    def refresh(self):
        app, win = self.app, self.win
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


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION} ― やりたいことからソフトを見つける")
        self.resize(1080, 720)
        with open(CATALOG_PATH, encoding="utf-8") as f:
            cat = json.load(f)
        self.purposes = cat["purposes"]
        self.apps = cat["apps"]
        self.state = installed_state()
        self.cards = {}
        self.queue = []          # [(action, app)]
        self.current = None      # (action, app)
        self.proc = None
        self.log_text = ""
        self.logs = {}           # pkg -> 最後の記録
        self.messages = {}       # pkg -> (文, 色)
        self._build_ui()
        self.show_home()

    # ---- 画面づくり
    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "🔍 やりたいこと・ソフトの名前で探す（例：動画　写真　Excel　ペイント）")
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
        self.nav.setMaximumWidth(260)
        self.nav.setIconSize(QSize(20, 20))
        f = self.nav.font()
        f.setPointSize(f.pointSize() + 1)
        self.nav.setFont(f)
        self.nav_items = []
        for key, label in (("home", "🏠 はじめに"),
                           ("windows", "🪟 Windows のあれの代わり"),
                           ("installed", "✅ 入れたソフト"),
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
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        rv.addWidget(self.heading)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        rv.addWidget(self.scroll, 1)
        split.addWidget(right)
        split.setSizes([250, 830])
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

    def _set_page(self, heading, widget):
        self.heading.setText(heading)
        self.scroll.setWidget(widget)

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
            "Windows で使っていたソフトの代わりを探すなら、左の"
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
        order = {"かんたん": 0, "ふつう": 1, "上級者向け": 2}
        apps.sort(key=lambda a: order.get(a.get("level"), 9))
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
        self._set_page("<h2>✅ 入れたソフト</h2>みつけ窓の一覧にあるソフトのうち、"
                       "このパソコンに入っているものです。",
                       self._card_list(apps, "まだ入っていません。"))

    def on_search(self, text):
        words = text.strip().lower().split()
        if not words:
            item = self.nav.currentItem()
            self.on_nav(item, None)
            return
        def hit(a):
            hay = " ".join([a["name"], a["desc"], a.get("keywords", ""),
                            " ".join(a.get("windows", []))] +
                           [p["label"] for p in self.purposes
                            if p["id"] in a["purposes"]]).lower()
            return all(w in hay for w in words)
        apps = [a for a in self.apps if hit(a)]
        self._set_page(f"<h2>🔍 「{text.strip()}」の検索結果（{len(apps)} 件）</h2>",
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
        key = item.data(Qt.UserRole) if item else "home"
        if key == "home":
            self.show_home()
        elif key == "windows":
            self.show_windows()
        elif key == "installed":
            self.show_installed()
        elif key and key.startswith("p:"):
            self.show_purpose(key[2:])

    # ---- 操作
    def job_of(self, app):
        if self.current and self.current[1]["pkg"] == app["pkg"]:
            return ("入れています…" if self.current[0] == "install"
                    else "消しています…") + "（パスワードを聞かれたら入力してください）"
        for action, a in self.queue:
            if a["pkg"] == app["pkg"]:
                return "順番を待っています…"
        return ""

    def refresh_card(self, app):
        c = self.cards.get(app["pkg"])
        if c:
            c.refresh()

    def request(self, action, app):
        if self.job_of(app):
            return
        if action == "remove":
            ans = QMessageBox.question(
                self, APP_NAME, f"「{app['name']}」を消しますか？\n"
                "（作ったファイルは消えません）")
            if ans != QMessageBox.Yes:
                return
        elif app.get("level") == "上級者向け":
            ans = QMessageBox.question(
                self, APP_NAME, f"「{app['name']}」は上級者向けのソフトです。"
                "入れてもよろしいですか？")
            if ans != QMessageBox.Yes:
                return
        self.messages.pop(app["pkg"], None)
        self.queue.append((action, app))
        self.refresh_card(app)
        self.next_job()

    def next_job(self):
        if self.current or not self.queue:
            return
        if shutil.which("pkexec") is None:
            QMessageBox.critical(self, APP_NAME, "pkexec が見つかりません。")
            self.queue.clear()
            return
        self.current = self.queue.pop(0)
        action, app = self.current
        fd, self.script = tempfile.mkstemp(prefix="mitsuke_", suffix=".sh")
        with os.fdopen(fd, "w") as f:
            f.write(job_script(action, app))
        self.log_text = ""
        self.refresh_card(app)
        self.footer.setText(f"「{app['name']}」を" +
                            ("入れています…" if action == "install" else "消しています…"))
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.on_output)
        self.proc.finished.connect(self.on_finished)
        self.proc.start("pkexec", ["/bin/bash", self.script])

    def on_output(self):
        self.log_text += bytes(self.proc.readAllStandardOutput()).decode(
            "utf-8", errors="replace")

    def on_finished(self, code, _status):
        self.on_output()
        try:
            os.remove(self.script)
        except Exception:
            pass
        action, app = self.current
        self.current = None
        self.logs[app["pkg"]] = self.log_text
        self.state = installed_state()
        ok = "##RESULT ok" in self.log_text
        if action == "install":
            ok = ok or is_installed(app, self.state)
            if ok:
                note = ""
                if app.get("after") in AFTER:
                    note = "\n" + AFTER[app["after"]]()
                self.messages[app["pkg"]] = (
                    "🎉 入りました！" + ("「開く」で使い始められます。"
                                     if not app.get("nolaunch") else "") + note,
                    "#2e7d32")
                self.footer.setText(f"「{app['name']}」が入りました。"
                                    "アプリの一覧（画面左下のボタン）からも開けます。")
            else:
                what, todo = explain_error(self.log_text, code)
                self.messages[app["pkg"]] = (f"⚠️ {what}\n{todo}", "#c62828")
                self.footer.setText(f"「{app['name']}」を入れられませんでした。{what}")
        else:
            ok = not is_installed(app, self.state)
            if ok:
                self.messages[app["pkg"]] = ("🗑️ 消しました。", "#555555")
                self.footer.setText(f"「{app['name']}」を消しました。")
            else:
                what, todo = explain_error(self.log_text, code)
                self.messages[app["pkg"]] = (f"⚠️ 消せませんでした。{what}\n{todo}",
                                             "#c62828")
                self.footer.setText(f"「{app['name']}」を消せませんでした。")
        self.refresh_card(app)
        for c in self.cards.values():
            if c.app is not app:
                c.refresh()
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
