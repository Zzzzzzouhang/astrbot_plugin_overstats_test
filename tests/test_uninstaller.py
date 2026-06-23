"""uninstaller 模块单元测试。

覆盖：BackendUninstaller 的 _dir_size_mb、get_disk_usage、preview、
uninstall（各模式）、uninstall_all、stop_only。
通过 mock ProcessRunner 和临时目录模拟真实文件操作。
"""
import asyncio
from pathlib import Path
from unittest.mock import patch, AsyncMock, MagicMock

import pytest

from deploy import uninstaller
from deploy.uninstaller import BackendUninstaller, UninstallResult


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #

def make_uninstaller(tmp_path: Path, process_running: bool = False) -> BackendUninstaller:
    """创建带临时目录和 mock runner 的卸载器。"""
    backend_dir = tmp_path / "overstats_backend"
    venv_dir = tmp_path / "overstats_backend_venv"
    runner = MagicMock()
    runner.is_alive = process_running
    runner.stop = AsyncMock(return_value=(True, "进程已停止"))
    return BackendUninstaller(backend_dir, venv_dir, runner)


def create_fake_backend(tmp_path: Path) -> tuple[Path, Path]:
    """创建模拟的后端目录结构（含数据库文件）。"""
    backend_dir = tmp_path / "overstats_backend"
    venv_dir = tmp_path / "overstats_backend_venv"

    # 后端代码目录
    backend_dir.mkdir(parents=True)
    (backend_dir / "run.py").write_text("# stub", encoding="utf-8")
    (backend_dir / "config").mkdir()
    (backend_dir / "config" / "config.py").write_text("API_HOST='127.0.0.1'", encoding="utf-8")

    # 模拟数据库文件（使用较大体积确保 _dir_size_mb 返回 > 0）
    db_dir = backend_dir / "src" / "db"
    db_dir.mkdir(parents=True)
    (db_dir / "match_stats.sqlite3").write_bytes(b"\x00" * (2 * 1024 * 1024))  # 2 MB
    (db_dir / "request_metrics.sqlite3").write_bytes(b"\x00" * (3 * 1024 * 1024))  # 3 MB

    # venv 目录
    venv_dir.mkdir(parents=True)
    (venv_dir / "Scripts").mkdir()
    (venv_dir / "Scripts" / "python.exe").write_bytes(b"\x00" * (5 * 1024 * 1024))  # 5 MB

    return backend_dir, venv_dir


# --------------------------------------------------------------------------- #
# _dir_size_mb
# --------------------------------------------------------------------------- #

class TestDirSize:
    def test_nonexistent_dir(self):
        assert BackendUninstaller._dir_size_mb(Path("/nonexistent/path")) == 0.0

    def test_empty_dir(self, tmp_path):
        assert BackendUninstaller._dir_size_mb(tmp_path) == 0.0

    def test_with_files(self, tmp_path):
        (tmp_path / "file1.txt").write_bytes(b"\x00" * 1024 * 1024)  # 1 MB
        (tmp_path / "file2.txt").write_bytes(b"\x00" * 512 * 1024)   # 0.5 MB
        size = BackendUninstaller._dir_size_mb(tmp_path)
        assert 1.4 <= size <= 1.6  # 约 1.5 MB

    def test_nested_files(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "nested.txt").write_bytes(b"\x00" * (2 * 1024 * 1024))  # 2 MB
        size = BackendUninstaller._dir_size_mb(tmp_path)
        assert size > 0


# --------------------------------------------------------------------------- #
# get_disk_usage
# --------------------------------------------------------------------------- #

class TestGetDiskUsage:
    def test_nonexistent_dirs(self, tmp_path):
        uni = make_uninstaller(tmp_path)
        usage = uni.get_disk_usage()
        assert usage["backend_code"] == 0.0
        assert usage["venv"] == 0.0
        assert usage["total"] == 0.0

    def test_with_backend_only(self, tmp_path):
        """仅后端目录存在（venv 不存在）。"""
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        # 删除 venv 目录，模拟仅后端存在的场景
        import shutil
        shutil.rmtree(venv_dir)
        uni = make_uninstaller(tmp_path)
        usage = uni.get_disk_usage()
        assert usage["backend_code"] > 0
        assert usage["venv"] == 0.0
        assert usage["total"] == usage["backend_code"]

    def test_with_venv_only(self, tmp_path):
        venv_dir = tmp_path / "overstats_backend_venv"
        venv_dir.mkdir(parents=True)
        (venv_dir / "python.exe").write_bytes(b"\x00" * (2 * 1024 * 1024))  # 2 MB
        uni = make_uninstaller(tmp_path)
        usage = uni.get_disk_usage()
        assert usage["backend_code"] == 0.0
        assert usage["venv"] > 0

    def test_with_both(self, tmp_path):
        create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path)
        usage = uni.get_disk_usage()
        assert usage["backend_code"] > 0
        assert usage["venv"] > 0
        assert usage["total"] == round(usage["backend_code"] + usage["venv"], 2)


# --------------------------------------------------------------------------- #
# preview
# --------------------------------------------------------------------------- #

class TestPreview:
    def test_empty_state(self, tmp_path):
        uni = make_uninstaller(tmp_path, process_running=False)
        preview = uni.preview()
        assert preview["process_running"] is False
        assert preview["backend_exists"] is False
        assert preview["venv_exists"] is False
        assert preview["db_files"] == []
        assert "disk_usage" in preview

    def test_with_backend(self, tmp_path):
        create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=True)
        preview = uni.preview()
        assert preview["process_running"] is True
        assert preview["backend_exists"] is True
        assert preview["venv_exists"] is True
        assert "match_stats.sqlite3" in preview["db_files"]
        assert "request_metrics.sqlite3" in preview["db_files"]

    def test_backend_no_db_dir(self, tmp_path):
        """后端目录存在但没有 src/db 子目录。"""
        backend_dir = tmp_path / "overstats_backend"
        backend_dir.mkdir(parents=True)
        (backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        uni = make_uninstaller(tmp_path)
        preview = uni.preview()
        assert preview["backend_exists"] is True
        assert preview["db_files"] == []


# --------------------------------------------------------------------------- #
# uninstall
# --------------------------------------------------------------------------- #

class TestUninstall:
    @pytest.mark.asyncio
    async def test_uninstall_nothing_to_delete(self, tmp_path):
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=True, delete_venv=True)
        assert result.success is True
        assert result.freed_space_mb == 0.0

    @pytest.mark.asyncio
    async def test_uninstall_process_running_stops_first(self, tmp_path):
        create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=True)
        result = await uni.uninstall(delete_code=True, delete_venv=True)
        assert result.success is True
        uni._runner.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_uninstall_process_not_running_skips_stop(self, tmp_path):
        create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=True, delete_venv=True)
        assert result.success is True
        uni._runner.stop.assert_not_called()

    @pytest.mark.asyncio
    async def test_uninstall_all_success(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=True, delete_venv=True)

        assert result.success is True
        assert result.freed_space_mb > 0
        assert not backend_dir.exists()
        assert not venv_dir.exists()
        assert any("[2/3]" in d for d in result.details)
        assert any("[3/3]" in d for d in result.details)

    @pytest.mark.asyncio
    async def test_uninstall_code_only(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=True, delete_venv=False)

        assert result.success is True
        assert not backend_dir.exists()
        assert venv_dir.exists()  # venv 保留

    @pytest.mark.asyncio
    async def test_uninstall_venv_only(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=False, delete_venv=True)

        assert result.success is True
        assert backend_dir.exists()  # 代码保留
        assert not venv_dir.exists()

    @pytest.mark.asyncio
    async def test_uninstall_keep_both(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=False, delete_venv=False)

        assert result.success is True
        assert backend_dir.exists()
        assert venv_dir.exists()
        assert result.freed_space_mb == 0.0

    @pytest.mark.asyncio
    async def test_uninstall_process_stop_failure_no_force(self, tmp_path):
        create_fake_backend(tmp_path)
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(return_value=(False, "停止失败"))
        uni = BackendUninstaller(
            tmp_path / "overstats_backend",
            tmp_path / "overstats_backend_venv",
            runner,
        )

        result = await uni.uninstall(delete_code=True, delete_venv=True, force=False)
        assert result.success is False
        assert "停止失败" in result.message or "强制" in result.message

    @pytest.mark.asyncio
    async def test_uninstall_process_stop_failure_with_force(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(return_value=(False, "停止失败"))
        uni = BackendUninstaller(backend_dir, venv_dir, runner)

        result = await uni.uninstall(delete_code=True, delete_venv=True, force=True)
        # force 模式下即使停止失败也继续删除
        assert not backend_dir.exists()
        assert not venv_dir.exists()

    @pytest.mark.asyncio
    async def test_uninstall_process_stop_exception_no_force(self, tmp_path):
        create_fake_backend(tmp_path)
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(side_effect=Exception("crash"))
        uni = BackendUninstaller(
            tmp_path / "overstats_backend",
            tmp_path / "overstats_backend_venv",
            runner,
        )

        result = await uni.uninstall(force=False)
        assert result.success is False
        assert "异常" in result.message

    @pytest.mark.asyncio
    async def test_uninstall_process_stop_exception_with_force(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(side_effect=Exception("crash"))
        uni = BackendUninstaller(backend_dir, venv_dir, runner)

        result = await uni.uninstall(force=True)
        assert not backend_dir.exists()

    @pytest.mark.asyncio
    async def test_uninstall_partial_failure(self, tmp_path):
        """删除代码失败但删除 venv 成功。"""
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)

        with patch("shutil.rmtree", side_effect=[
            Exception("backend rmtree failed"),  # 第一次调用（backend）失败
            None,  # 第二次调用（venv）成功
        ]):
            result = await uni.uninstall(delete_code=True, delete_venv=True)

        # 部分失败：success=False，但有错误信息
        assert result.success is False
        assert "错误" in result.message or "部分" in result.message

    @pytest.mark.asyncio
    async def test_uninstall_nonexistent_backend_dir(self, tmp_path):
        """后端目录不存在时的卸载。"""
        venv_dir = tmp_path / "overstats_backend_venv"
        venv_dir.mkdir(parents=True)
        (venv_dir / "python.exe").write_bytes(b"\x00" * (2 * 1024 * 1024))  # 2 MB

        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=True, delete_venv=True)
        assert result.success is True
        assert not venv_dir.exists()

    @pytest.mark.asyncio
    async def test_uninstall_nonexistent_venv_dir(self, tmp_path):
        """venv 目录不存在时的卸载。"""
        backend_dir = tmp_path / "overstats_backend"
        backend_dir.mkdir(parents=True)
        (backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall(delete_code=True, delete_venv=True)
        assert result.success is True
        assert not backend_dir.exists()


# --------------------------------------------------------------------------- #
# uninstall_all
# --------------------------------------------------------------------------- #

class TestUninstallAll:
    @pytest.mark.asyncio
    async def test_uninstall_all_deletes_everything(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.uninstall_all()
        assert result.success is True
        assert not backend_dir.exists()
        assert not venv_dir.exists()

    @pytest.mark.asyncio
    async def test_uninstall_all_with_force(self, tmp_path):
        backend_dir, venv_dir = create_fake_backend(tmp_path)
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(return_value=(False, "fail"))
        uni = BackendUninstaller(backend_dir, venv_dir, runner)

        result = await uni.uninstall_all(force=True)
        assert not backend_dir.exists()
        assert not venv_dir.exists()


# --------------------------------------------------------------------------- #
# stop_only
# --------------------------------------------------------------------------- #

class TestStopOnly:
    @pytest.mark.asyncio
    async def test_stop_only_process_not_running(self, tmp_path):
        uni = make_uninstaller(tmp_path, process_running=False)
        result = await uni.stop_only()
        assert result.success is True
        assert "未运行" in result.message

    @pytest.mark.asyncio
    async def test_stop_only_success(self, tmp_path):
        uni = make_uninstaller(tmp_path, process_running=True)
        result = await uni.stop_only()
        assert result.success is True
        uni._runner.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_stop_only_failure(self, tmp_path):
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(return_value=(False, "stop failed"))
        uni = BackendUninstaller(
            tmp_path / "overstats_backend",
            tmp_path / "overstats_backend_venv",
            runner,
        )
        result = await uni.stop_only()
        assert result.success is False

    @pytest.mark.asyncio
    async def test_stop_only_exception(self, tmp_path):
        runner = MagicMock()
        runner.is_alive = True
        runner.stop = AsyncMock(side_effect=Exception("crash"))
        uni = BackendUninstaller(
            tmp_path / "overstats_backend",
            tmp_path / "overstats_backend_venv",
            runner,
        )
        result = await uni.stop_only()
        assert result.success is False
        assert "异常" in result.message


# --------------------------------------------------------------------------- #
# UninstallResult dataclass
# --------------------------------------------------------------------------- #

class TestUninstallResult:
    def test_defaults(self):
        r = UninstallResult(success=True, message="ok")
        assert r.success is True
        assert r.message == "ok"
        assert r.details == []
        assert r.freed_space_mb == 0.0

    def test_with_details(self):
        r = UninstallResult(
            success=False,
            message="partial",
            details=["step1", "step2"],
            freed_space_mb=12.5,
        )
        assert r.details == ["step1", "step2"]
        assert r.freed_space_mb == 12.5
