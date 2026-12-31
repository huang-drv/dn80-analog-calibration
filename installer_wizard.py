"""DN80 模拟量精度校准 —— 图形化安装向导（支持 Win7 SP1 / Win10 / Win11）。

4 步标准安装流程：
  1. 欢迎界面
  2. 选择安装目录与快捷方式选项（默认安装到用户可写目录，避免 Program Files 写报告权限报错）
  3. 解压安装（实时进度条 + 文件名）
  4. 安装完成（勾选立即运行）
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import zipfile

APP_NAME = "DN80 模拟量精度校准"
APP_VERSION = "V1.0"
APP_EXE = f"{APP_NAME}.exe"
CONFIG_FILES = ("channels_config.json", "ao_channels_config.json")


def _resource_path(name: str) -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / name
    return Path(__file__).resolve().parent / name


def _default_install_dir() -> str:
    # 优先装在 D:\DN80_模拟量精度校准（若有 D 盘），否则装在当前用户 LocalAppData\Programs 下
    # 避免装进 C:\Program Files 导致程序写 TestReports / channels_config.json 时被 UAC 拦截
    if os.path.isdir("D:\\"):
        return os.path.join("D:\\", APP_NAME)
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app, "Programs", APP_NAME)


def _create_shortcut(lnk_path: Path, target_path: Path, work_dir: Path, icon_path: Path, desc: str) -> None:
    """创建 Windows 快捷方式 (.lnk)，兼容 Win7 / Win10 / Win11（通过 WScript.Shell）。"""
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    vbs = (
        'Set oWS = WScript.CreateObject("WScript.Shell")\n'
        f'Set oLink = oWS.CreateShortcut("{str(lnk_path)}")\n'
        f'oLink.TargetPath = "{str(target_path)}"\n'
        f'oLink.WorkingDirectory = "{str(work_dir)}"\n'
        f'oLink.Description = "{desc}"\n'
    )
    if icon_path.exists():
        vbs += f'oLink.IconLocation = "{str(icon_path)}, 0"\n'
    vbs += "oLink.Save\n"

    fd, tmp_vbs = tempfile.mkstemp(suffix=".vbs")
    try:
        with os.fdopen(fd, "w", encoding="gb18030", errors="replace") as f:
            f.write(vbs)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["cscript", "//nologo", tmp_vbs],
            check=False,
            creationflags=creationflags,
            timeout=10,
        )
    finally:
        try:
            os.remove(tmp_vbs)
        except Exception:
            pass


def _desktop_dir() -> Path:
    return Path(os.path.join(os.path.expanduser("~"), "Desktop"))


def _start_menu_dir() -> Path:
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / APP_NAME


class InstallerWizard(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION} - 安装向导")
        self.geometry("620x430")
        self.resizable(False, False)
        self.configure(bg="#F5F7FA")

        ico = _resource_path("app.ico")
        if ico.exists():
            try:
                self.iconbitmap(str(ico))
            except Exception:
                pass

        # 居中显示
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"620x430+{(sw - 620) // 2}+{(sh - 430) // 2}")

        self.install_dir_var = tk.StringVar(value=_default_install_dir())
        self.desktop_lnk_var = tk.BooleanVar(value=True)
        self.startmenu_lnk_var = tk.BooleanVar(value=True)
        self.keep_cfg_var = tk.BooleanVar(value=True)
        self.launch_after_var = tk.BooleanVar(value=True)

        self._step = 0
        self._installing = False
        self._installed_exe: Path | None = None

        self._build_layout()
        self._show_step(0)

    def _build_layout(self):
        # 顶部蓝色横幅
        self.header = tk.Frame(self, bg="#1565C0", height=74)
        self.header.pack(fill="x", side="top")
        self.header.pack_propagate(False)

        self.header_title = tk.Label(
            self.header,
            text=f"{APP_NAME} {APP_VERSION}",
            bg="#1565C0", fg="white",
            font=("Microsoft YaHei", 15, "bold"),
            anchor="w",
        )
        self.header_title.pack(fill="x", padx=22, pady=(14, 2))

        self.header_sub = tk.Label(
            self.header,
            text="欢迎使用安装向导",
            bg="#1565C0", fg="#E3F2FD",
            font=("Microsoft YaHei", 9),
            anchor="w",
        )
        self.header_sub.pack(fill="x", padx=22, pady=(0, 8))

        # 中间内容区
        self.content = tk.Frame(self, bg="#F5F7FA")
        self.content.pack(fill="both", expand=True, padx=24, pady=18)

        # 底部分隔线 + 按钮栏
        sep = tk.Frame(self, bg="#CFD8DC", height=1)
        sep.pack(fill="x", side="bottom", pady=(0, 54))
        sep.pack_forget()

        footer_wrap = tk.Frame(self, bg="#FFFFFF", height=56, highlightbackground="#CFD8DC", highlightthickness=1)
        footer_wrap.pack(fill="x", side="bottom")
        footer_wrap.pack_propagate(False)

        self.step_lbl = tk.Label(
            footer_wrap, text="步骤 1 / 4", bg="#FFFFFF", fg="#607D8B",
            font=("Microsoft YaHei", 9),
        )
        self.step_lbl.pack(side="left", padx=20)

        self.cancel_btn = tk.Button(
            footer_wrap, text="取消", width=10, command=self._on_cancel,
            font=("Microsoft YaHei", 9), bg="#ECEFF1", fg="#37474F", relief="flat",
        )
        self.cancel_btn.pack(side="right", padx=(6, 18), pady=12)

        self.next_btn = tk.Button(
            footer_wrap, text="下一步 >", width=12, command=self._on_next,
            font=("Microsoft YaHei", 9, "bold"), bg="#1565C0", fg="white", relief="flat",
        )
        self.next_btn.pack(side="right", padx=6, pady=12)

        self.back_btn = tk.Button(
            footer_wrap, text="< 上一步", width=10, command=self._on_back,
            font=("Microsoft YaHei", 9), bg="#ECEFF1", fg="#37474F", relief="flat",
        )
        self.back_btn.pack(side="right", padx=6, pady=12)

        # 构造 4 个步骤页面
        self.pages = [
            self._build_page_welcome(),
            self._build_page_options(),
            self._build_page_progress(),
            self._build_page_finish(),
        ]

    def _build_page_welcome(self) -> tk.Frame:
        f = tk.Frame(self.content, bg="#F5F7FA")
        tk.Label(
            f, text=f"欢迎安装「{APP_NAME}」",
            bg="#F5F7FA", fg="#263238", font=("Microsoft YaHei", 13, "bold"), anchor="w",
        ).pack(fill="x", pady=(4, 12))

        desc = (
            "本向导将把「DN80 模拟量精度校准」安装到您的计算机上。\n\n"
            "• 支持系统：Windows 7 SP1 / Windows 10 / Windows 11（64位）\n"
            "• 核心功能：AI 10V / AI 5V / AO 10V / AO3 自动校准与精度测试、\n"
            "  扫码枪条码自动拆分、Excel 汇总报告自动生成与历史曲线对比\n"
            "• 安装过程无需联网，不修改系统 Python 环境\n\n"
            "建议在继续前关闭正在运行的旧版程序，然后点击「下一步」继续。"
        )
        tk.Label(
            f, text=desc, bg="#F5F7FA", fg="#455A64",
            font=("Microsoft YaHei", 9), justify="left", anchor="nw",
        ).pack(fill="both", expand=True)
        return f

    def _build_page_options(self) -> tk.Frame:
        f = tk.Frame(self.content, bg="#F5F7FA")
        tk.Label(
            f, text="选择安装位置", bg="#F5F7FA", fg="#263238",
            font=("Microsoft YaHei", 10, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 6))

        row = tk.Frame(f, bg="#F5F7FA")
        row.pack(fill="x", pady=(0, 8))

        entry = tk.Entry(row, textvariable=self.install_dir_var, font=("Microsoft YaHei", 9))
        entry.pack(side="left", fill="x", expand=True, ipady=4)

        tk.Button(
            row, text="浏览…", width=9, command=self._browse_dir,
            font=("Microsoft YaHei", 9), bg="#E3F2FD", fg="#1565C0", relief="flat",
        ).pack(side="left", padx=(8, 0), ipady=2)

        tk.Label(
            f,
            text="提示：测试报告 (TestReports) 与通道配置文件将保存在安装目录内，请选择有读写权限的目录。",
            bg="#F5F7FA", fg="#607D8B", font=("Microsoft YaHei", 8), anchor="w",
        ).pack(fill="x", pady=(0, 14))

        tk.Label(
            f, text="附加任务", bg="#F5F7FA", fg="#263238",
            font=("Microsoft YaHei", 10, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 6))

        for text, var in (
            ("创建桌面快捷方式", self.desktop_lnk_var),
            ("创建开始菜单快捷方式（含卸载入口）", self.startmenu_lnk_var),
            ("覆盖升级时保留已有的通道配置文件（channels_config.json / ao_channels_config.json）", self.keep_cfg_var),
        ):
            tk.Checkbutton(
                f, text=text, variable=var, bg="#F5F7FA", fg="#37474F",
                activebackground="#F5F7FA", font=("Microsoft YaHei", 9), anchor="w",
            ).pack(fill="x", pady=3)
        return f

    def _build_page_progress(self) -> tk.Frame:
        f = tk.Frame(self.content, bg="#F5F7FA")
        tk.Label(
            f, text="正在安装文件，请稍候…", bg="#F5F7FA", fg="#263238",
            font=("Microsoft YaHei", 11, "bold"), anchor="w",
        ).pack(fill="x", pady=(18, 12))

        self.progress = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 10))

        self.prog_pct_lbl = tk.Label(
            f, text="0%", bg="#F5F7FA", fg="#1565C0",
            font=("Microsoft YaHei", 10, "bold"), anchor="w",
        )
        self.prog_pct_lbl.pack(fill="x")

        self.prog_file_lbl = tk.Label(
            f, text="准备解压安装包…", bg="#F5F7FA", fg="#607D8B",
            font=("Microsoft YaHei", 8), anchor="w",
        )
        self.prog_file_lbl.pack(fill="x", pady=(6, 0))
        return f

    def _build_page_finish(self) -> tk.Frame:
        f = tk.Frame(self.content, bg="#F5F7FA")
        tk.Label(
            f, text=f"「{APP_NAME}」安装完成！",
            bg="#F5F7FA", fg="#1B5E20", font=("Microsoft YaHei", 13, "bold"), anchor="w",
        ).pack(fill="x", pady=(12, 12))

        self.finish_info_lbl = tk.Label(
            f, text="", bg="#F5F7FA", fg="#455A64",
            font=("Microsoft YaHei", 9), justify="left", anchor="nw",
        )
        self.finish_info_lbl.pack(fill="x", pady=(0, 18))

        tk.Checkbutton(
            f, text=f"立即启动 {APP_NAME}", variable=self.launch_after_var,
            bg="#F5F7FA", fg="#263238", activebackground="#F5F7FA",
            font=("Microsoft YaHei", 10, "bold"), anchor="w",
        ).pack(fill="x", pady=4)
        return f

    def _browse_dir(self):
        chosen = filedialog.askdirectory(initialdir=self.install_dir_var.get(), title="选择安装目录")
        if chosen:
            p = Path(chosen)
            if p.name != APP_NAME:
                p = p / APP_NAME
            self.install_dir_var.set(str(p))

    def _show_step(self, step: int):
        self._step = step
        for p in self.pages:
            p.pack_forget()
        self.pages[step].pack(fill="both", expand=True)

        subs = [
            "步骤 1：欢迎使用安装向导",
            "步骤 2：选择安装路径与快捷方式",
            "步骤 3：正在复制程序文件",
            "步骤 4：安装完成",
        ]
        self.header_sub.config(text=subs[step])
        self.step_lbl.config(text=f"步骤 {step + 1} / 4")

        if step == 0:
            self.back_btn.config(state="disabled")
            self.next_btn.config(text="下一步 >", state="normal")
            self.cancel_btn.config(state="normal")
        elif step == 1:
            self.back_btn.config(state="normal")
            self.next_btn.config(text="开始安装", state="normal")
            self.cancel_btn.config(state="normal")
        elif step == 2:
            self.back_btn.config(state="disabled")
            self.next_btn.config(text="安装中…", state="disabled")
            self.cancel_btn.config(state="disabled")
        elif step == 3:
            self.back_btn.config(state="disabled")
            self.next_btn.config(text="完成", state="normal")
            self.cancel_btn.config(state="disabled")

    def _on_back(self):
        if self._step > 0 and not self._installing:
            self._show_step(self._step - 1)

    def _on_cancel(self):
        if self._installing:
            return
        if messagebox.askyesno("取消安装", "确定要退出安装向导吗？"):
            self.destroy()

    def _on_next(self):
        if self._step == 0:
            self._show_step(1)
        elif self._step == 1:
            target = self.install_dir_var.get().strip()
            if not target:
                messagebox.showwarning("路径为空", "请先选择安装目录。")
                return
            self._show_step(2)
            self._start_install(Path(target))
        elif self._step == 3:
            if self.launch_after_var.get() and self._installed_exe and self._installed_exe.exists():
                try:
                    subprocess.Popen([str(self._installed_exe)], cwd=str(self._installed_exe.parent))
                except Exception as e:
                    messagebox.showwarning("启动失败", f"程序已安装，但自动启动失败：\n{e}")
            self.destroy()

    def _start_install(self, target_dir: Path):
        self._installing = True
        make_desktop = self.desktop_lnk_var.get()
        make_startmenu = self.startmenu_lnk_var.get()
        keep_cfg = self.keep_cfg_var.get()

        def _worker():
            try:
                payload = _resource_path("app_payload.zip")
                if not payload.exists():
                    raise FileNotFoundError(f"安装包内缺少程序压缩包：{payload}")

                # 备份用户已有配置文件（覆盖升级模式）
                saved_cfgs: dict[str, bytes] = {}
                if keep_cfg and target_dir.exists():
                    for cfg in CONFIG_FILES:
                        p = target_dir / cfg
                        if p.exists():
                            saved_cfgs[cfg] = p.read_bytes()

                target_dir.mkdir(parents=True, exist_ok=True)

                with zipfile.ZipFile(payload, "r") as zf:
                    members = zf.infolist()
                    total = max(len(members), 1)
                    for idx, info in enumerate(members, start=1):
                        zf.extract(info, target_dir)
                        if idx % 8 == 0 or idx == total:
                            pct = int(idx / total * 92)
                            self.after(0, self._update_progress, pct, info.filename)

                # 恢复已有配置
                for cfg, raw in saved_cfgs.items():
                    (target_dir / cfg).write_bytes(raw)

                exe_path = target_dir / APP_EXE
                ico_path = target_dir / "app.ico"
                if not ico_path.exists():
                    src_ico = _resource_path("app.ico")
                    if src_ico.exists():
                        shutil.copy2(src_ico, ico_path)

                # 生成卸载脚本
                self.after(0, self._update_progress, 95, "正在创建快捷方式与卸载脚本…")
                uninst_bat = target_dir / "卸载程序.bat"
                desktop_lnk = _desktop_dir() / f"{APP_NAME}.lnk"
                start_dir = _start_menu_dir()
                uninst_bat.write_text(
                    "@echo off\r\n"
                    "chcp 65001 >nul\r\n"
                    f'echo 正在卸载 {APP_NAME} ...\r\n'
                    f'taskkill /f /im "{APP_EXE}" >nul 2>&1\r\n'
                    f'del /f /q "{desktop_lnk}" >nul 2>&1\r\n'
                    f'rmdir /s /q "{start_dir}" >nul 2>&1\r\n'
                    "echo 快捷方式已清理。如需彻底删除程序与测试报告，请手动删除本文件夹。\r\n"
                    "pause\r\n",
                    encoding="utf-8",
                )

                if make_desktop:
                    _create_shortcut(desktop_lnk, exe_path, target_dir, ico_path, APP_NAME)
                if make_startmenu:
                    _create_shortcut(start_dir / f"{APP_NAME}.lnk", exe_path, target_dir, ico_path, APP_NAME)
                    _create_shortcut(start_dir / f"卸载 {APP_NAME}.lnk", uninst_bat, target_dir, ico_path, f"卸载 {APP_NAME}")

                self._installed_exe = exe_path
                self.after(0, self._on_install_success, target_dir, make_desktop, make_startmenu)
            except Exception as e:
                self.after(0, self._on_install_error, str(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_progress(self, pct: int, fname: str):
        self.progress["value"] = pct
        self.prog_pct_lbl.config(text=f"{pct}%")
        short = fname if len(fname) <= 68 else "…" + fname[-65:]
        self.prog_file_lbl.config(text=f"正在解压：{short}")

    def _on_install_success(self, target_dir: Path, desktop: bool, startmenu: bool):
        self._installing = False
        self._update_progress(100, "安装完成")
        extras = []
        if desktop:
            extras.append("桌面快捷方式")
        if startmenu:
            extras.append("开始菜单快捷方式")
        extra_txt = "、".join(extras) if extras else "无"
        self.finish_info_lbl.config(
            text=(
                f"安装目录：{target_dir}\n"
                f"已创建：{extra_txt}\n\n"
                "点击「完成」退出安装向导。"
            )
        )
        self._show_step(3)

    def _on_install_error(self, err: str):
        self._installing = False
        messagebox.showerror("安装失败", f"安装过程中发生错误：\n\n{err}")
        self._show_step(1)


if __name__ == "__main__":
    app = InstallerWizard()
    app.mainloop()
