r"""启动引导（给别人用时也通用）：检查依赖 → 缺则自动装到工具目录下的 .venv → 启动本地服务。

用法（由 启动.bat 调用）：
    python app/bootstrap.py            # 检查→（必要时）安装依赖→启动服务
    python app/bootstrap.py --check    # 只打印依赖状态（0=齐全，2=缺依赖）

依赖清单见 requirements.txt（exerpy[aspen,costs,viz]：自带 pandas/numpy/CoolProp/pywin32/plotly/matplotlib/openpytea 等）。
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQ = ROOT / "requirements.txt"
VENV = ROOT / ".venv"
# 国内镜像按实测速度排序（华为云最快；阿里云曾实测很慢放最后兜底）
MIRRORS = [
    "https://repo.huaweicloud.com/repository/pypi/simple/",
    "https://mirrors.cloud.tencent.com/pypi/simple/",
    "https://pypi.tuna.tsinghua.edu.cn/simple/",
    "https://mirrors.aliyun.com/pypi/simple/",
]
MODULES = [
    ("exerpy", "exerpy"),
    ("win32com", "pywin32"),
    ("pandas", "pandas"),
    ("numpy", "numpy"),
    ("matplotlib", "matplotlib"),
    ("plotly", "plotly"),
    ("openpytea", "openpytea"),
    ("docx", "python-docx"),
    ("PIL", "pillow"),
    ("openpyxl", "openpyxl"),
    ("thermo", "thermo"),
]


def missing() -> list[str]:
    miss = []
    for mod, label in MODULES:
        try:
            if importlib.util.find_spec(mod) is None:
                miss.append(label)
        except Exception:
            miss.append(label)
    return miss


def pip_install(py: str) -> bool:
    if not REQ.is_file():
        print(f"[!] 找不到依赖清单：{REQ}")
        return False
    for mirror in MIRRORS:
        print(f"[安装] 使用镜像：{mirror}")
        cmd = [py, "-m", "pip", "install", "-r", str(REQ), "-i", mirror,
               "--disable-pip-version-check", "--no-input"]
        try:
            rc = subprocess.call(cmd)
        except Exception as e:
            print(f"[安装] 调用 pip 失败：{e}")
            rc = 1
        if rc == 0:
            return True
        print(f"[安装] 该镜像失败（rc={rc}），换下一个镜像…")
    return False


def main() -> int:
    check_only = "--check" in sys.argv
    miss = missing()
    if not miss:
        if check_only:
            print(f"[ok] 依赖齐全（Python {sys.version.split()[0]}：{sys.executable}）")
            return 0
        sys.path.insert(0, str(ROOT / "app"))
        import server
        return int(server.main() or 0)

    print(f"[!] 缺少运行依赖：{', '.join(miss)}")
    if check_only:
        print("    运行 启动.bat 可按提示自动安装；或手动执行：")
        print(f"    \"{sys.executable}\" -m pip install -r \"{REQ}\" -i {MIRRORS[0]}")
        return 2

    print("首次使用需要安装依赖（只装在本工具目录的 .venv 里，不影响系统 Python；约 1–3 分钟，需联网）。")
    try:
        input("按回车开始安装，Ctrl+C 取消…")
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        return 1

    vpy = VENV / "Scripts" / "python.exe"
    if not vpy.is_file():
        print("[环境] 创建独立环境 .venv …")
        rc = subprocess.call([sys.executable, "-m", "venv", str(VENV)])
        if rc != 0 or not vpy.is_file():
            print("[环境] 创建 .venv 失败，改为直接装到当前 Python（可能装到用户目录）。")
            vpy = None

    target = str(vpy) if vpy is not None else sys.executable
    if not pip_install(target):
        print("[!] 依赖安装失败：请检查网络，或按上表镜像手动 pip install -r requirements.txt。")
        return 1

    if "--install-only" in sys.argv:
        # 仅验证安装结果（自测用）
        return subprocess.call([target, str(Path(__file__).resolve()), "--check"])

    if vpy is not None:
        # 用 .venv 的解释器重新进入引导（此时依赖齐全 → 直接起服务）
        return subprocess.call([str(vpy), str(Path(__file__).resolve())])
    print("[!] 依赖已安装到当前 Python，请重新运行 启动.bat。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
