# -*- coding: utf-8 -*-
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files


root = Path(SPECPATH)
libraries = [str(root / ".runtime" / name) for name in ("python", "native") if (root / ".runtime" / name).is_dir()]
sys.path[:0] = libraries
datas = [(str(root / "web"), "web"), (str(root / "studio" / "wan_tool.py"), "studio")]
datas += collect_data_files("webview", includes=["js/**/*", "lib/**/*"])
datas += collect_data_files("pythonnet")
datas += collect_data_files("clr_loader")

analysis = Analysis(
    [str(root / "app.py")],
    pathex=libraries,
    datas=datas,
    hiddenimports=["webview.platforms.winforms", "webview.platforms.edgechromium"],
    excludes=["numpy", "matplotlib", "scipy", "IPython", "pytest", "tkinter", "gevent", "PyQt5", "PySide6", "cv2", "torch"],
    # Each process imports from its extracted copy, including subtitle modules first used late in a render.
    noarchive=True,
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    name="映格分镜工作台",
    console=False,
    icon=str(root / "web" / "app.ico"),
)
