#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""みつけ窓の一覧（catalog.json）の点検道具

公開する前に、一覧に載っているソフトが今も本当に入れられるかを調べます。

  python3 tools/check_catalog.py              … 全部調べる
  python3 tools/check_catalog.py --codename resolute
  python3 tools/check_catalog.py --only apt   … apt だけ（snap / flatpak / github も指定できる）

調べること
  - 一覧の形（名前の重なり、目的・セットのつながり、むずかしさの書き方など）
  - apt     : Ubuntu の配布元に、そのパッケージ（と一緒に入れるもの）があるか
  - snap    : Snap Store にあるか
  - flatpak : Flathub にあるか
  - github  : 最新リリースに、DEB ファイルが付いているか
問題があれば ❌ を出し、終わりの番号を 1 にします。
"""
import argparse
import concurrent.futures as cf
import json
import lzma
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(HERE, "..", "catalog.json")
ARCHIVE = "http://archive.ubuntu.com/ubuntu"
UA = {"User-Agent": "mitsuke-mado-catalog-check"}
KINDS = ("apt", "snap", "flatpak", "github")
LEVELS = ("かんたん", "ふつう", "上級者向け")


def get(url, headers=None, method="GET", timeout=60):
    req = urllib.request.Request(url, headers=dict(UA, **(headers or {})), method=method)
    return urllib.request.urlopen(req, timeout=timeout)


def default_codename():
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VERSION_CODENAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "resolute"


# ------------------------------------------------------------------ 一覧の形
def check_structure(cat):
    errs = []
    pids = {p["id"] for p in cat.get("purposes", [])}
    names, pkgs = set(), set()
    for a in cat.get("apps", []):
        n = a.get("name", "?")
        for k in ("name", "kind", "pkg", "level", "purposes", "desc"):
            if not a.get(k):
                errs.append(f"{n}: 「{k}」がありません")
        if a.get("kind") not in KINDS:
            errs.append(f"{n}: 種類「{a.get('kind')}」がおかしいです")
        if a.get("level") not in LEVELS:
            errs.append(f"{n}: むずかしさ「{a.get('level')}」がおかしいです")
        if a.get("kind") == "github" and "/" not in a.get("repo", ""):
            errs.append(f"{n}: GitHub のソフトなのに repo がありません")
        for p in a.get("purposes", []):
            if p not in pids:
                errs.append(f"{n}: 目的「{p}」が見つかりません")
        if n in names:
            errs.append(f"{n}: 名前が重なっています")
        if a.get("pkg") in pkgs:
            errs.append(f"{n}: パッケージ名「{a.get('pkg')}」が重なっています")
        names.add(n)
        pkgs.add(a.get("pkg"))
    for st in cat.get("sets", []):
        for n in st.get("apps", []):
            if n not in names:
                errs.append(f"セット「{st.get('label')}」: 「{n}」が一覧にありません")
    for p in pids:
        if not any(p in a.get("purposes", []) for a in cat.get("apps", [])):
            errs.append(f"目的「{p}」に入っているソフトがありません")
    return errs


# ------------------------------------------------------------------ apt
def apt_names(codename):
    names = set()
    for pocket in (codename, codename + "-updates"):
        for comp in ("main", "universe", "multiverse", "restricted"):
            url = f"{ARCHIVE}/dists/{pocket}/{comp}/binary-amd64/Packages.xz"
            try:
                data = lzma.decompress(get(url, timeout=120).read()).decode(
                    "utf-8", errors="replace")
            except Exception as e:
                if pocket == codename:
                    raise RuntimeError(f"{url} を読めませんでした: {e}")
                continue
            for line in data.splitlines():
                if line.startswith("Package: "):
                    names.add(line[9:].strip())
                elif line.startswith("Provides: "):
                    for p in line[10:].split(","):
                        names.add(p.strip().split(" ")[0])
    return names


# ------------------------------------------------------------- snap / flatpak / github
def check_snap(app):
    try:
        get(f"https://api.snapcraft.io/v2/snaps/info/{app['pkg']}",
            {"Snap-Device-Series": "16"}, timeout=30)
        return ""
    except urllib.error.HTTPError as e:
        return "Snap Store にありません" if e.code == 404 else f"Snap Store: {e}"


def check_flatpak(app):
    try:
        data = json.loads(get(f"https://flathub.org/api/v2/appstream/{app['pkg']}",
                              timeout=30).read() or b"null")
        return "" if data else "Flathub にありません"
    except urllib.error.HTTPError as e:
        return "Flathub にありません" if e.code == 404 else f"Flathub: {e}"


def check_github(app):
    repo, pkg = app["repo"], app["pkg"]
    try:
        final = get(f"https://github.com/{repo}/releases/latest",
                    method="HEAD", timeout=30).geturl()
    except urllib.error.HTTPError as e:
        return f"リポジトリが見つかりません（{e.code}）"
    tag = final.rstrip("/").rsplit("/", 1)[1]
    if tag in ("releases", "latest"):
        return "リリースがまだありません"
    ver = tag[1:] if tag[:1] in "vV" else tag
    for arch in ("all", "amd64"):
        url = f"https://github.com/{repo}/releases/download/{tag}/{pkg}_{ver}_{arch}.deb"
        try:
            get(url, method="HEAD", timeout=30)
            return ""
        except urllib.error.HTTPError:
            continue
    return f"最新リリース {tag} に {pkg}_{ver}_all.deb がありません"


CHECKERS = {"snap": check_snap, "flatpak": check_flatpak, "github": check_github}


def main():
    ap = argparse.ArgumentParser(description="みつけ窓の一覧を点検します")
    ap.add_argument("--codename", default=default_codename(),
                    help="Ubuntu の版の名前（例: resolute）")
    ap.add_argument("--only", choices=KINDS, help="この種類だけ調べる")
    ap.add_argument("--catalog", default=CATALOG)
    args = ap.parse_args()

    with open(args.catalog, encoding="utf-8") as f:
        cat = json.load(f)
    apps = [a for a in cat["apps"] if not args.only or a["kind"] == args.only]
    problems = []

    print("■ 一覧の形")
    errs = check_structure(cat)
    for e in errs:
        print("  ❌", e)
    if not errs:
        print("  ✅ 問題なし")
    problems += errs

    apt_apps = [a for a in apps if a["kind"] == "apt"]
    if apt_apps:
        print(f"■ apt（Ubuntu {args.codename}）… {len(apt_apps)} 本")
        try:
            names = apt_names(args.codename)
            bad = 0
            for a in apt_apps:
                for p in [a["pkg"]] + a.get("extra", []):
                    if p not in names:
                        msg = f"{a['name']}: {p} が配布元にありません"
                        print("  ❌", msg)
                        problems.append(msg)
                        bad += 1
            if not bad:
                print("  ✅ 全部あります")
        except RuntimeError as e:
            print("  ⚠️ ", e)
            problems.append(str(e))

    for kind in ("snap", "flatpak", "github"):
        ks = [a for a in apps if a["kind"] == kind]
        if not ks:
            continue
        print(f"■ {kind} … {len(ks)} 本")
        with cf.ThreadPoolExecutor(8) as ex:
            results = list(ex.map(lambda a: (a, CHECKERS[kind](a)), ks))
        bad = [(a, r) for a, r in results if r]
        for a, r in bad:
            msg = f"{a['name']}（{a.get('repo') or a['pkg']}）: {r}"
            print("  ❌", msg)
            problems.append(msg)
        if not bad:
            print("  ✅ 全部あります")

    print()
    if problems:
        print(f"⚠️  直したほうがいいところが {len(problems)} か所あります。")
        return 1
    print("🎉 一覧は全部だいじょうぶです。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.URLError as e:
        print("インターネットにつながりませんでした:", e)
        sys.exit(2)
