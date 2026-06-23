"""Git 操作封装：检测可用性、clone、pull、stash、获取 commit hash。

使用 asyncio.create_subprocess_exec 异步执行 git 命令，不阻塞事件循环。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger("astrbot")

# Windows 下 subprocess 需要避免控制台窗口弹出
_CREATE_NO_WINDOW = 0x08000000


def _creationflags():
    """跨平台获取子进程创建标志，Windows 下隐藏控制台窗口。"""
    import sys
    if sys.platform == "win32":
        return _CREATE_NO_WINDOW
    return 0


async def _run_git(args: list[str], cwd: str | Path | None = None, timeout: float = 120.0) -> tuple[int, str, str]:
    """执行 git 命令并返回 (returncode, stdout, stderr)。

    Args:
        args: git 子命令参数列表，如 ["--version"] 或 ["clone", url, target]
        cwd: 工作目录
        timeout: 超时秒数
    """
    cmd = ["git", *args]
    logger.debug(f"[OverstatsDeploy] git: {' '.join(cmd)} (cwd={cwd})")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_creationflags(),
        )
    except FileNotFoundError:
        # git 未安装
        return 127, "", "git command not found"
    except Exception as e:
        return 1, "", str(e)

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return 124, "", "git command timed out"

    stdout = stdout_bytes.decode("utf-8", errors="replace").strip()
    stderr = stderr_bytes.decode("utf-8", errors="replace").strip()
    return proc.returncode if proc.returncode is not None else 1, stdout, stderr


async def check_git_available() -> bool:
    """检测系统是否安装了 git。"""
    rc, _, _ = await _run_git(["--version"], timeout=10.0)
    return rc == 0


async def clone(repo_url: str, target_dir: str | Path) -> tuple[bool, str]:
    """克隆仓库到目标目录。

    Returns:
        (success, message)
    """
    target = Path(target_dir)
    if target.exists() and any(target.iterdir()):
        return False, f"目标目录已存在且非空: {target}"

    target.parent.mkdir(parents=True, exist_ok=True)
    rc, stdout, stderr = await _run_git(
        ["clone", "--depth", "1", repo_url, str(target)],
        timeout=600.0,
    )
    if rc == 0:
        return True, f"克隆成功: {repo_url}"
    msg = stderr or stdout or f"git clone 失败，退出码 {rc}"
    if rc == 127:
        msg = "未检测到 git 命令，请先安装 git 并确保在 PATH 中可用。"
    return False, msg


async def pull(repo_dir: str | Path) -> tuple[bool, str]:
    """拉取远程仓库最新更新。

    Returns:
        (success, message)
    """
    rc, stdout, stderr = await _run_git(
        ["pull", "--ff-only"],
        cwd=repo_dir,
        timeout=300.0,
    )
    if rc == 0:
        return True, stdout or "已是最新"
    msg = stderr or stdout or f"git pull 失败，退出码 {rc}"
    if rc == 127:
        msg = "未检测到 git 命令。"
    return False, msg


async def fetch_and_reset(repo_dir: str | Path, remote: str = "origin", branch: str = "main") -> tuple[bool, str]:
    """强制拉取并重置到远程分支（用于更新流程，丢弃本地提交但保留未跟踪文件）。

    Returns:
        (success, message)
    """
    rc, _, stderr = await _run_git(["fetch", remote, branch], cwd=repo_dir, timeout=300.0)
    if rc != 0:
        return False, stderr or "git fetch 失败"

    rc, stdout, stderr = await _run_git(["reset", "--hard", f"{remote}/{branch}"], cwd=repo_dir, timeout=60.0)
    if rc != 0:
        return False, stderr or "git reset 失败"
    return True, stdout or "已重置到远程最新"


async def get_commit_hash(repo_dir: str | Path) -> str:
    """获取当前 HEAD 的 commit hash（短）。失败返回 "unknown"。"""
    rc, stdout, _ = await _run_git(["rev-parse", "--short", "HEAD"], cwd=repo_dir, timeout=15.0)
    if rc == 0 and stdout:
        return stdout
    return "unknown"


async def is_inside_repo(repo_dir: str | Path) -> bool:
    """判断目录是否是一个 git 仓库。"""
    rc, _, _ = await _run_git(["rev-parse", "--is-inside-work-tree"], cwd=repo_dir, timeout=10.0)
    return rc == 0


async def get_remote_url(repo_dir: str | Path) -> str:
    """获取 origin 远程地址。失败返回空字符串。"""
    rc, stdout, _ = await _run_git(["config", "--get", "remote.origin.url"], cwd=repo_dir, timeout=10.0)
    if rc == 0:
        return stdout.strip()
    return ""
