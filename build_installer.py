"""将 dist\\DN80 模拟量精度校准\\ 封装为单文件图形化安装程序 Setup.exe。

用法（使用 Win7 兼容环境打包，生成的 Setup.exe 同时支持 Win7 SP1 / Win10 / Win11）：
    $env:SCPI_QT_LIB='PyQt5'
    .\\.venv-win7\\Scripts\\python.exe build_installer.py
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import zipfile

APP_NAME = "DN80 模拟量精度校准"
SETUP_NAME = f"{APP_NAME}_Setup"
ROOT = Path(__file__).resolve().parent


def _zip_folder(src_dir: Path, out_zip: Path) -> int:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(src_dir))
                count += 1
    return count


def main() -> int:
    app_dir = ROOT / "dist" / APP_NAME
    if not (app_dir / f"{APP_NAME}.exe").exists():
        print(f"[ERR] 未找到已打包程序：{app_dir / (APP_NAME + '.exe')}")
        print("请先运行 build_app.py 生成程序目录。")
        return 1

    payload_zip = ROOT / "build" / "app_payload.zip"
    print(f"[1/2] 正在压缩程序目录：{app_dir} -> {payload_zip} ...")
    n_files = _zip_folder(app_dir, payload_zip)
    mb = payload_zip.stat().st_size / (1024 * 1024)
    print(f"      压缩完成：共 {n_files} 个文件，压缩包大小 {mb:.1f} MB")

    icon = ROOT / "app.ico"
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name", SETUP_NAME,
        "--add-data", f"{payload_zip}{os.pathsep}.",
    ]
    if icon.exists():
        args += ["--icon", str(icon), "--add-data", f"{icon}{os.pathsep}."]
    # 排除重型科学计算与 Qt 库，保持安装程序轻量且零依赖冲突
    for mod in (
        "PyQt5", "PyQt6", "PySide2", "PySide6",
        "numpy", "openpyxl", "pyqtgraph", "pyvisa", "serial", "usb",
        "matplotlib", "scipy", "IPython", "PIL", "cryptography",
    ):
        args += ["--exclude-module", mod]
    args.append("installer_wizard.py")

    print("[2/2] 正在生成单文件安装程序 Setup.exe ...")
    ret = subprocess.run(args, cwd=ROOT).returncode
    if ret != 0:
        print(f"[失败] PyInstaller 退出码 {ret}")
        return ret

    out_exe = ROOT / "dist" / f"{SETUP_NAME}.exe"
    out_mb = out_exe.stat().st_size / (1024 * 1024) if out_exe.exists() else 0.0
    print()
    print(f"安装程序生成完成：{out_exe} ({out_mb:.1f} MB)")
    print("直接把这一个 Setup.exe 拷到 Win7 / Win10 电脑上双击，按向导安装即可！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
