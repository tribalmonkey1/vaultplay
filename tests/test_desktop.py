import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import os, sys, tempfile, shutil
from pathlib import Path
repo = Path(_HERE).parent
tmp = Path(tempfile.mkdtemp())
os.environ["XDG_DATA_HOME"] = str(tmp/"share")
os.environ["HOME"] = str(tmp/"home"); (tmp/"home").mkdir()
os.environ["VAULTPLAY_CONFIG_DIR"] = str(tmp/"cfg")
# fake AppDir with hicolor icons
appdir = tmp/"AppDir"
for s in (16,32,48,128,256):
    d = appdir/"usr/share/icons/hicolor"/f"{s}x{s}"/"apps"; d.mkdir(parents=True)
    src = repo/"assets"/(f"icon_{s}.png" if s!=256 else "icon.png")
    shutil.copy(src, d/"vaultplay.png")
weird = tmp/'My Apps $HOME "x" `y` 100%'/"VaultPlay-x86_64.AppImage"
weird.parent.mkdir(); weird.write_text("#!/bin/sh\n"); weird.chmod(0o755)
os.environ["APPDIR"] = str(appdir); os.environ["APPIMAGE"] = str(weird)
sys.path.insert(0, str(repo/"src"))
import desktop_integration as di
assert di.status() == di.NOT_INSTALLED, di.status()
print(di.install())
assert di.status() == di.INSTALLED, di.status()
print(di.desktop_file_path().read_text())
assert di.installed_exec_target() == str(weird), di.installed_exec_target()
icons = sorted(p.relative_to(tmp) for p in (tmp/"share/icons").rglob("*.png")); print(icons); assert len(icons)==5
# Icon= is the installed 256px file's full path (a bare name could fail to
# resolve, leaving KDE's task bar with no icon)
icon = di._read_entry()["Icon"]
assert icon == str(tmp/"share/icons/hicolor/256x256/apps/vaultplay.png") and Path(icon).is_file(), icon
print("icon path ok")
# an entry from 0.6.0 (bare "Icon=vaultplay") → offered a repair, which fixes it
txt = di.desktop_file_path().read_text().replace(f"Icon={icon}", "Icon=vaultplay")
di.desktop_file_path().write_text(txt)
assert di.status() == di.STALE, di.status()
di.install(); assert di.status() == di.INSTALLED and di._read_entry()["Icon"] == icon
print("bare-name icon repaired")
# desktop-file-validate if available
import subprocess
if shutil.which("desktop-file-validate"):
    print("validate:", subprocess.run(["desktop-file-validate", str(di.desktop_file_path())],capture_output=True,text=True))
# stale: move AppImage
moved = tmp/"elsewhere.AppImage"; shutil.move(weird, moved); os.environ["APPIMAGE"]=str(moved)
assert di.status() == di.STALE; print("stale ok")
di.install(); assert di.status()==di.INSTALLED and di.installed_exec_target()==str(moved); print("repair ok")
# foreign file refusal
print(di.uninstall()); assert di.status()==di.NOT_INSTALLED and not list((tmp/"share/icons").rglob("*.png"))
di.desktop_file_path().write_text("[Desktop Entry]\nName=Other\nExec=foo\n")
ok,msg = di.uninstall(); assert not ok and di.desktop_file_path().exists(); print(msg)
# source mode
del os.environ["APPIMAGE"]; assert di.status()==di.NOT_APPIMAGE
print("ALL OK")
