r"""Aspen 进程管理：列出 / 停止本机 Aspen Plus 进程（AspenPlus.exe、apmain.exe）。

- 每个分析任务（pipeline / radrun / advrun）开始前对 Aspen 进程做一次快照，结束时自动清理
  「本次任务新产生的」Aspen 进程（任务开始前已在运行的实例保留，不动用户自己开的 Aspen）；
- 报告页 / 首页的「停止 Aspen」按钮调用 /api/stop_aspen，一键清掉全部残留的 Aspen 进程。
"""
from __future__ import annotations

import subprocess

_TARGET_IMAGES = ("aspenplus.exe", "apmain.exe")


def _snapshot() -> dict:
    """返回 {pid: 进程名}：只含 AspenPlus.exe / apmain.exe。"""
    out: dict = {}
    try:
        cp = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=20)
        raw = cp.stdout or b""
        text = None
        for enc in ("mbcs", "utf-8", "gbk", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            return out
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith('"'):
                continue
            parts = [p.strip().strip('"') for p in line.split('","')]
            if len(parts) < 2:
                continue
            img = parts[0].strip().lower()
            if img in _TARGET_IMAGES:
                try:
                    out[int(parts[1])] = parts[0].strip()
                except Exception:
                    pass
    except Exception:
        pass
    return out


def list_aspen_pids() -> dict:
    """当前运行中的 Aspen 进程 {pid: name}。"""
    return _snapshot()


def stop_aspen(pids=None) -> dict:
    """停止 Aspen 进程。pids=None → 停止全部 AspenPlus.exe / amain.exe；pids 给定 → 只停其中仍存在的。"""
    before = _snapshot()
    if pids is None:
        targets = list(before.keys())
    else:
        targets = []
        for p in pids:
            try:
                ip = int(p)
            except Exception:
                continue
            if ip in before:
                targets.append(ip)
    killed, failed = [], []
    for pid in targets:
        name = before.get(pid, "")
        try:
            cp = subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=20)
            if getattr(cp, "returncode", 1) == 0:
                killed.append({"pid": pid, "name": name})
            else:
                err = ""
                try:
                    err = (cp.stderr or cp.stdout or b"").decode("mbcs", errors="ignore").strip()[:160]
                except Exception:
                    pass
                failed.append({"pid": pid, "name": name, "error": err or f"taskkill rc={getattr(cp, 'returncode', '?')}"})
        except Exception as e:
            failed.append({"pid": pid, "name": name, "error": str(e)})
    after = _snapshot()
    return {"ok": True, "killed": killed, "failed": failed,
            "running_before": len(before), "running_after": len(after),
            "still_running": [{"pid": p, "name": n} for p, n in after.items()]}


def snapshot_pids() -> set:
    """任务开始前调用：返回当前 Aspen 进程 PID 集合（用于结束时只清理本次新产生的）。"""
    return set(_snapshot().keys())


def cleanup_new(base_pids) -> list:
    """任务结束时调用：停止不在 base_pids 里的 Aspen 进程（本次任务产生的），返回被停止的列表。"""
    try:
        base = set(int(x) for x in (base_pids or ()))
    except Exception:
        base = set()
    cur = _snapshot()
    new_pids = [p for p in cur.keys() if p not in base]
    if not new_pids:
        return []
    res = stop_aspen(new_pids)
    return res.get("killed") or []
