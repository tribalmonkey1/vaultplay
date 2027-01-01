"""Check the source tree and staged AppImage from outside the repository."""
from importlib import import_module
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[2]


def probe(source):
    sys.path.insert(0, str(source))
    import main
    from PyQt6.QtWidgets import QApplication
    from core import desktop_integration
    from launch import profile_shortcut
    from ui import controller_icons
    from ui.settings.settings_view import SettingsView

    app = QApplication([])
    for path in source.rglob("*.py"):
        relative = path.relative_to(source).with_suffix("")
        parts = relative.parts[:-1] if path.name == "__init__.py" else relative.parts
        module = import_module(".".join(parts))
        assert Path(module.__file__).resolve() == path, path

    assert SettingsView.APP_VERSION == (ROOT / "VERSION").read_text().strip()
    assert not main._load_app_icon().isNull()
    assets = (source if os.environ.get("APPDIR") else ROOT) / "assets"
    assert desktop_integration._bundled_icon(128) == assets / "icon_128.png"
    assert controller_icons.find("a") == assets / "controller/a.svg"
    assert not controller_icons.pixmap("a").isNull()
    token = "a" * 32
    command = shlex.split(profile_shortcut.command(token))
    launcher = [os.environ["APPIMAGE"]] if "APPIMAGE" in os.environ else [sys.executable, str(source / "main.py")]
    assert command == [*launcher, "--launch-profile", token]
    app.quit()


def check_layout():
    with TemporaryDirectory() as folder:
        work = Path(folder).resolve()
        appdir = work / "VaultPlay AppDir"
        staged = appdir / "usr/bin"
        subprocess.run([sys.executable, ROOT / "scripts/stage_app.py", appdir],
                       cwd=work, check=True)
        source = ROOT / "src"
        assert {p.relative_to(source) for p in source.rglob("*.py")} == {
            p.relative_to(staged) for p in staged.rglob("*.py")}
        assert not list(staged.rglob("__pycache__"))
        for asset in (ROOT / "assets").rglob("*"):
            if asset.is_file():
                assert (staged / asset.relative_to(ROOT)).read_bytes() == asset.read_bytes()

        env = dict(os.environ, HOME=str(work), QT_QPA_PLATFORM="offscreen",
                   QT_QPA_PLATFORMTHEME="generic")
        env.pop("APPIMAGE", None)
        env.pop("APPDIR", None)
        for location in (source, staged):
            if location == staged:
                env.update(APPDIR=str(appdir), APPIMAGE=str(work / "VaultPlay Test.AppImage"))
            subprocess.run([sys.executable, "-B", Path(__file__).resolve(), "--probe", location],
                           cwd=work, env=env, check=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        probe(Path(sys.argv[2]))
    else:
        check_layout()
