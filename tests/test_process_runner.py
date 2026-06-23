"""process_runner 模块单元测试。

覆盖：ProcessRunner 的 start/stop/wait_for_health/cleanup/_sync_kill_fallback，
以及 is_alive/started/get_recent_logs/clear_logs 等属性和方法。
通过 mock asyncio.create_subprocess_exec 和 aiohttp 模拟子进程与网络。
"""
import asyncio
import signal
import sys
from unittest.mock import patch, AsyncMock, MagicMock, PropertyMock
from pathlib import Path

import pytest

from deploy import process_runner


# --------------------------------------------------------------------------- #
# 纯属性/方法测试（无需 mock 子进程）
# --------------------------------------------------------------------------- #

class TestProcessRunnerBasics:
    def test_is_alive_no_process(self):
        runner = process_runner.ProcessRunner()
        assert runner.is_alive is False

    def test_is_alive_running(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = None
        assert runner.is_alive is True

    def test_is_alive_exited(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = 0
        assert runner.is_alive is False

    def test_started_default_false(self):
        runner = process_runner.ProcessRunner()
        assert runner.started is False

    def test_started_true_after_start(self):
        runner = process_runner.ProcessRunner()
        runner._started = True
        assert runner.started is True

    def test_append_log(self):
        runner = process_runner.ProcessRunner()
        runner._append_log("line1")
        runner._append_log("line2")
        assert runner.get_recent_logs(10) == ["line1", "line2"]

    def test_append_empty_log_ignored(self):
        runner = process_runner.ProcessRunner()
        runner._append_log("")
        assert runner.get_recent_logs(10) == []

    def test_get_recent_logs_all(self):
        runner = process_runner.ProcessRunner()
        for i in range(5):
            runner._append_log(f"line{i}")
        assert runner.get_recent_logs(0) == [f"line{i}" for i in range(5)]

    def test_get_recent_logs_negative(self):
        runner = process_runner.ProcessRunner()
        for i in range(5):
            runner._append_log(f"line{i}")
        assert runner.get_recent_logs(-1) == [f"line{i}" for i in range(5)]

    def test_get_recent_logs_limited(self):
        runner = process_runner.ProcessRunner()
        for i in range(10):
            runner._append_log(f"line{i}")
        result = runner.get_recent_logs(3)
        assert result == ["line7", "line8", "line9"]

    def test_log_buffer_maxlen(self):
        runner = process_runner.ProcessRunner(max_log_lines=3)
        for i in range(5):
            runner._append_log(f"line{i}")
        result = runner.get_recent_logs(10)
        assert len(result) == 3
        assert result == ["line2", "line3", "line4"]

    def test_clear_logs(self):
        runner = process_runner.ProcessRunner()
        runner._append_log("line1")
        runner.clear_logs()
        assert runner.get_recent_logs(10) == []


# --------------------------------------------------------------------------- #
# start
# --------------------------------------------------------------------------- #

class TestStart:
    @pytest.mark.asyncio
    async def test_already_running(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = None
        ok, msg = await runner.start("/fake", "/fake/python", "127.0.0.1", 18080)
        assert ok is False
        assert "已在运行" in msg

    @pytest.mark.asyncio
    async def test_no_run_py(self, tmp_path):
        runner = process_runner.ProcessRunner()
        ok, msg = await runner.start(tmp_path, "/fake/python", "127.0.0.1", 18080)
        assert ok is False
        assert "run.py" in msg

    @pytest.mark.asyncio
    async def test_python_not_found(self, tmp_path):
        (tmp_path / "run.py").write_text("# stub", encoding="utf-8")
        runner = process_runner.ProcessRunner()

        with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError()):
            ok, msg = await runner.start(tmp_path, "/nonexistent/python", "127.0.0.1", 18080)
        assert ok is False
        assert "python" in msg.lower()

    @pytest.mark.asyncio
    async def test_generic_exception(self, tmp_path):
        (tmp_path / "run.py").write_text("# stub", encoding="utf-8")
        runner = process_runner.ProcessRunner()

        with patch("asyncio.create_subprocess_exec", side_effect=OSError("boom")):
            ok, msg = await runner.start(tmp_path, "/fake/python", "127.0.0.1", 18080)
        assert ok is False
        assert "boom" in msg

    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        (tmp_path / "run.py").write_text("# stub", encoding="utf-8")
        runner = process_runner.ProcessRunner()

        proc = AsyncMock()
        proc.pid = 99999
        proc.returncode = None
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(return_value=b"")  # EOF immediately

        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            ok, msg = await runner.start(tmp_path, "/fake/python", "127.0.0.1", 18080)

        assert ok is True
        assert "99999" in msg
        assert runner.started is True
        assert runner.is_alive is True

        # 清理 reader task
        if runner._reader_task:
            runner._reader_task.cancel()
            try:
                await runner._reader_task
            except (asyncio.CancelledError, Exception):
                pass


# --------------------------------------------------------------------------- #
# stop
# --------------------------------------------------------------------------- #

class TestStop:
    @pytest.mark.asyncio
    async def test_no_process(self):
        runner = process_runner.ProcessRunner()
        ok, msg = await runner.stop()
        assert ok is True
        assert "无运行" in msg

    @pytest.mark.asyncio
    async def test_already_exited(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = 0
        ok, msg = await runner.stop()
        assert ok is True
        assert "已退出" in msg
        assert runner._process is None

    @pytest.mark.asyncio
    @pytest.mark.skipif(sys.platform == "win32", reason="Unix SIGTERM path")
    async def test_stop_unix_success(self):
        runner = process_runner.ProcessRunner()
        proc = AsyncMock()
        proc.pid = 12345
        proc.returncode = None
        proc.send_signal = MagicMock()
        proc.wait = AsyncMock(return_value=0)

        runner._process = proc

        ok, msg = await runner.stop(timeout=5.0)
        assert ok is True
        assert "12345" in msg
        proc.send_signal.assert_called_with(signal.SIGTERM)

    @pytest.mark.asyncio
    @pytest.mark.skipif(sys.platform != "win32", reason="Windows taskkill path")
    async def test_stop_windows_success(self):
        runner = process_runner.ProcessRunner()
        proc = AsyncMock()
        proc.pid = 12345
        proc.returncode = None

        kill_proc = AsyncMock()
        kill_proc.communicate = AsyncMock(return_value=(b"", b""))

        runner._process = proc

        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=kill_proc)):
            ok, msg = await runner.stop(timeout=5.0)
        assert ok is True
        assert "12345" in msg

    @pytest.mark.asyncio
    @pytest.mark.skipif(sys.platform == "win32", reason="Unix SIGKILL fallback")
    async def test_stop_unix_sigterm_timeout_sigkill(self):
        runner = process_runner.ProcessRunner()
        proc = AsyncMock()
        proc.pid = 12345
        proc.returncode = None
        proc.send_signal = MagicMock()
        proc.wait = AsyncMock(side_effect=asyncio.TimeoutError())
        proc.kill = MagicMock()

        runner._process = proc

        with patch("asyncio.wait_for", side_effect=asyncio.TimeoutError()):
            # 第一次 wait_for 超时，第二次也超时 → kill 兜底
            ok, msg = await runner.stop(timeout=0.01)
        assert ok is True

    @pytest.mark.asyncio
    async def test_stop_exception_fallback_kill(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = 12345
        proc.returncode = None
        proc.kill = MagicMock()

        if sys.platform == "win32":
            # Windows: taskkill 失败时走 kill() 兜底
            proc.send_signal = MagicMock()
            runner._process = proc
            kill_proc = AsyncMock()
            kill_proc.communicate = AsyncMock(side_effect=Exception("taskkill fail"))

            with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=kill_proc)):
                ok, msg = await runner.stop(timeout=5.0)
        else:
            # Unix: send_signal 失败时走 kill() 兜底
            proc.send_signal = MagicMock(side_effect=Exception("signal failed"))
            proc.wait = AsyncMock(return_value=0)
            runner._process = proc

            ok, msg = await runner.stop(timeout=5.0)

        assert ok is True
        proc.kill.assert_called()

    @pytest.mark.asyncio
    async def test_stop_cancels_reader_task(self):
        runner = process_runner.ProcessRunner()

        if sys.platform == "win32":
            # Windows: 需要模拟 taskkill 成功 + returncode=None 的运行中进程
            proc = MagicMock()
            proc.pid = 12345
            proc.returncode = None
            runner._process = proc

            kill_proc = AsyncMock()
            kill_proc.communicate = AsyncMock(return_value=(b"", b""))

            async def dummy_task():
                await asyncio.sleep(100)
            runner._reader_task = asyncio.create_task(dummy_task())

            with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=kill_proc)):
                await runner.stop(timeout=5.0)
        else:
            # Unix: 需要模拟 SIGTERM 成功 + returncode=None 的运行中进程
            proc = AsyncMock()
            proc.pid = 12345
            proc.returncode = None
            proc.send_signal = MagicMock()
            proc.wait = AsyncMock(return_value=0)
            runner._process = proc

            async def dummy_task():
                await asyncio.sleep(100)
            runner._reader_task = asyncio.create_task(dummy_task())

            await runner.stop(timeout=5.0)

        assert runner._reader_task is None


# --------------------------------------------------------------------------- #
# wait_for_health
# --------------------------------------------------------------------------- #

class TestWaitForHealth:
    @pytest.mark.asyncio
    async def test_health_success_json(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = None  # 进程存活

        resp = AsyncMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"ok": True, "service": "overstats-core"})

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__ = AsyncMock(return_value=resp)
        ctx_manager.__aexit__ = AsyncMock(return_value=None)

        session = MagicMock()
        session.get = MagicMock(return_value=ctx_manager)

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=session)
        session_ctx.__aexit__ = AsyncMock(return_value=None)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            ok, msg = await runner.wait_for_health("127.0.0.1", 18080, timeout=5.0)

        assert ok is True
        assert "就绪" in msg

    @pytest.mark.asyncio
    async def test_health_success_text_fallback(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = None

        resp = AsyncMock()
        resp.status = 200
        resp.json = AsyncMock(side_effect=Exception("not json"))
        resp.text = AsyncMock(return_value='{"ok": true}')

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__ = AsyncMock(return_value=resp)
        ctx_manager.__aexit__ = AsyncMock(return_value=None)

        session = MagicMock()
        session.get = MagicMock(return_value=ctx_manager)

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=session)
        session_ctx.__aexit__ = AsyncMock(return_value=None)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            ok, msg = await runner.wait_for_health("127.0.0.1", 18080, timeout=5.0)

        assert ok is True

    @pytest.mark.asyncio
    async def test_health_timeout(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = None

        import aiohttp

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__ = AsyncMock(side_effect=aiohttp.ClientConnectorError(
            connection_key=MagicMock(), os_error=OSError("refused")
        ))
        ctx_manager.__aexit__ = AsyncMock(return_value=None)

        session = MagicMock()
        session.get = MagicMock(return_value=ctx_manager)

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=session)
        session_ctx.__aexit__ = AsyncMock(return_value=None)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            ok, msg = await runner.wait_for_health("127.0.0.1", 18080, timeout=0.5, interval=0.1)

        assert ok is False
        assert "超时" in msg

    @pytest.mark.asyncio
    async def test_process_exited_immediately(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = 1  # 进程已退出

        ok, msg = await runner.wait_for_health("127.0.0.1", 18080, timeout=5.0)

        assert ok is False
        assert "退出" in msg

    @pytest.mark.asyncio
    async def test_health_http_error_status(self):
        runner = process_runner.ProcessRunner()
        runner._process = MagicMock()
        runner._process.returncode = None

        resp = AsyncMock()
        resp.status = 500
        resp.json = AsyncMock(return_value={"error": "internal"})

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__ = AsyncMock(return_value=resp)
        ctx_manager.__aexit__ = AsyncMock(return_value=None)

        session = MagicMock()
        session.get = MagicMock(return_value=ctx_manager)

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=session)
        session_ctx.__aexit__ = AsyncMock(return_value=None)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            ok, msg = await runner.wait_for_health("127.0.0.1", 18080, timeout=0.5, interval=0.1)

        assert ok is False
        assert "500" in msg

    @pytest.mark.asyncio
    async def test_health_no_process(self):
        """没有进程时仍可检测（manual 模式下进程为 None）。"""
        runner = process_runner.ProcessRunner()
        runner._process = None

        resp = AsyncMock()
        resp.status = 200
        resp.json = AsyncMock(return_value={"ok": True})

        ctx_manager = AsyncMock()
        ctx_manager.__aenter__ = AsyncMock(return_value=resp)
        ctx_manager.__aexit__ = AsyncMock(return_value=None)

        session = MagicMock()
        session.get = MagicMock(return_value=ctx_manager)

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=session)
        session_ctx.__aexit__ = AsyncMock(return_value=None)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            ok, msg = await runner.wait_for_health("127.0.0.1", 18080, timeout=5.0)

        assert ok is True


# --------------------------------------------------------------------------- #
# cleanup & _sync_kill_fallback
# --------------------------------------------------------------------------- #

class TestCleanup:
    @pytest.mark.asyncio
    async def test_cleanup_no_process(self):
        runner = process_runner.ProcessRunner()
        await runner.cleanup()  # 不应抛异常

    @pytest.mark.asyncio
    async def test_cleanup_success(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = 12345
        proc.returncode = 0  # 已退出
        runner._process = proc

        await runner.cleanup()
        assert runner._process is None

    @pytest.mark.asyncio
    async def test_cleanup_stop_exception_falls_back(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = 12345
        proc.returncode = None
        proc.send_signal = MagicMock(side_effect=Exception("fail"))
        proc.kill = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        runner._process = proc

        # stop 内部捕获异常不会抛出，但如果有未捕获的异常 cleanup 会兜底
        with patch.object(runner, "stop", new=AsyncMock(side_effect=Exception("stop failed"))):
            with patch.object(runner, "_sync_kill_fallback") as mock_fallback:
                await runner.cleanup()
            mock_fallback.assert_called_once()

    def test_sync_kill_fallback_no_process(self):
        runner = process_runner.ProcessRunner()
        runner._sync_kill_fallback()  # 不应抛异常

    def test_sync_kill_fallback_no_pid(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = None
        runner._process = proc
        runner._sync_kill_fallback()
        # pid 为 None 时函数提前返回，不设置 _process = None
        # （只有真正执行 kill 后才在 finally 中置 None）
        assert runner._process is proc

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows path")
    def test_sync_kill_fallback_windows(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = 12345
        runner._process = proc

        with patch("subprocess.run") as mock_run:
            runner._sync_kill_fallback()
        mock_run.assert_called_once()
        assert runner._process is None

    @pytest.mark.skipif(sys.platform == "win32", reason="Unix path")
    def test_sync_kill_fallback_unix(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = 12345
        runner._process = proc

        with patch("os.kill") as mock_kill:
            runner._sync_kill_fallback()
        mock_kill.assert_called_once_with(12345, signal.SIGKILL)
        assert runner._process is None

    def test_sync_kill_fallback_exception_handled(self):
        runner = process_runner.ProcessRunner()
        proc = MagicMock()
        proc.pid = 12345
        runner._process = proc

        if sys.platform == "win32":
            with patch("subprocess.run", side_effect=Exception("kill failed")):
                runner._sync_kill_fallback()
        else:
            with patch("os.kill", side_effect=Exception("kill failed")):
                runner._sync_kill_fallback()
        # 不应抛异常，且 _process 被置 None
        assert runner._process is None
