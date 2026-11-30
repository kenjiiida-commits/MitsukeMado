#!/bin/bash
# みつけ窓 の DEB パッケージを作る
#   使い方:  bash build_deb.sh
#   できたら: sudo apt install ./mitsuke-mado_0.5.0_all.deb
set -e
cd "$(dirname "$0")"

VER=0.5.0
PKG=mitsuke-mado
ROOT=build/${PKG}_${VER}_all

rm -rf build
mkdir -p "$ROOT/DEBIAN" "$ROOT/usr/lib/$PKG" "$ROOT/usr/bin" \
         "$ROOT/usr/share/applications" "$ROOT/usr/share/doc/$PKG" \
         "$ROOT/usr/share/icons/hicolor/scalable/apps" \
         "$ROOT/usr/share/polkit-1/actions"

install -m 644 mitsuke_mado.py catalog.json mitsuke-mado.svg "$ROOT/usr/lib/$PKG/"
install -m 755 mitsuke-helper "$ROOT/usr/lib/$PKG/mitsuke-helper"
install -m 644 io.github.kenjiiidacommits.mitsukemado.policy "$ROOT/usr/share/polkit-1/actions/"
install -m 644 mitsuke-mado.svg "$ROOT/usr/share/icons/hicolor/scalable/apps/$PKG.svg"
install -m 644 LICENSE "$ROOT/usr/share/doc/$PKG/copyright"

cat > "$ROOT/usr/bin/$PKG" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /usr/lib/mitsuke-mado/mitsuke_mado.py "$@"
EOF
chmod 755 "$ROOT/usr/bin/$PKG"

cat > "$ROOT/usr/share/applications/$PKG.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Mitsuke-mado
Name[ja]=みつけ窓
Comment=Find and install apps easily for Ubuntu beginners
Comment[ja]=やりたいことからソフトを見つけて、ボタン1つで入れる
Exec=mitsuke-mado
Icon=mitsuke-mado
Terminal=false
Categories=System;Settings;PackageManager;
Keywords=install;software;app;store;ソフト;インストール;アプリ;
EOF

cat > "$ROOT/DEBIAN/control" <<EOF
Package: $PKG
Version: $VER
Section: admin
Priority: optional
Architecture: all
Depends: python3, python3-pyside6.qtwidgets, python3-pyside6.qtgui, python3-pyside6.qtcore, python3-yaml, pkexec | policykit-1
Maintainer: Kenji Iida <kenjiiida-commits@users.noreply.github.com>
Homepage: https://github.com/kenjiiida-commits/MitsukeMado
Description: Find and install apps easily for Ubuntu beginners
 Mitsuke-mado helps Ubuntu beginners find apps by what they want to do
 or by the Windows software they used, and install, open or remove
 them with a single button. It also offers recommended app sets,
 favorites, screenshots and one-click updates.
EOF

dpkg-deb --build --root-owner-group "$ROOT" "${PKG}_${VER}_all.deb"
echo "できました: ${PKG}_${VER}_all.deb"
