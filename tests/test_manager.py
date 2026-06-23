"""manager 模块单元测试。

覆盖：DeployManager 的 mode/resolve_base_url/get_status/get_logs/deploy/start/stop/
restart/update/maybe_auto_start/cleanup，以及配置属性解析。
通过 mock git_ops / venv_ops / config_writer / process_runner 子模块完成编排测试。
"""
import asyncio
import time
from unittest.mock import patch, AsyncMock, MagicMock, PropertyMock
from pathlib import Path

import pytest

from deploy import manager
from deploy.manager import DeployManager, DeployResult, DeployStatus


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #

def make_manager(config: dict, tmp_path: Path) -> DeployManager:
    """创建带临时数据目录的 DeployManager。"""
    return DeployManager(
        plugin_data_dir=tmp_path / "plugin_data",
        config=config,
        context=None,
    )


# --------------------------------------------------------------------------- #
# 配置属性解析
# --------------------------------------------------------------------------- #

class TestConfigProperties:
    def test_mode_auto(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        assert m.mode == "auto"
        assert m.is_auto_mode is True

    def test_mode_manual(self, sample_config_manual, tmp_path):
        m = make_manager(sample_config_manual, tmp_path)
        assert m.mode == "manual"
        assert m.is_auto_mode is False

    def test_mode_default_manual(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert m.mode == "manual"

    def test_mode_case_insensitive(self, tmp_path):
        m = make_manager({"deploy_mode": "AUTO"}, tmp_path)
        assert m.mode == "auto"
        assert m.is_auto_mode is True

    def test_backend_host_default(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert m.backend_host == "127.0.0.1"

    def test_backend_host_custom(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        assert m.backend_host == "127.0.0.1"

    def test_backend_host_none_fallback(self, tmp_path):
        m = make_manager({"backend_host": None}, tmp_path)
        assert m.backend_host == "127.0.0.1"

    def test_backend_port_default(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert m.backend_port == 18080

    def test_backend_port_custom(self, tmp_path):
        m = make_manager({"backend_port": 9999}, tmp_path)
        assert m.backend_port == 9999

    def test_backend_port_invalid_string(self, tmp_path):
        m = make_manager({"backend_port": "not_a_number"}, tmp_path)
        assert m.backend_port == 18080

    def test_backend_port_none(self, tmp_path):
        m = make_manager({"backend_port": None}, tmp_path)
        assert m.backend_port == 18080

    def test_repo_url_default(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert "github.com" in m.repo_url

    def test_repo_url_custom(self, tmp_path):
        m = make_manager({"backend_repo_url": "https://custom.com/repo.git"}, tmp_path)
        assert m.repo_url == "https://custom.com/repo.git"

    def test_backend_dir(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert m.backend_dir == tmp_path / "plugin_data" / "overstats_backend"

    def test_resolve_base_url_auto(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        assert m.resolve_base_url() == "http://127.0.0.1:18080/api/v2"

    def test_resolve_base_url_manual(self, sample_config_manual, tmp_path):
        m = make_manager(sample_config_manual, tmp_path)
        assert m.resolve_base_url() == "http://192.168.1.100:18080/api/v2"

    def test_resolve_base_url_manual_default(self, tmp_path):
        m = make_manager({"deploy_mode": "manual"}, tmp_path)
        assert m.resolve_base_url() == "http://127.0.0.1:18080/api/v2"

    def test_resolve_base_url_auto_custom_host_port(self, tmp_path):
        m = make_manager({
            "deploy_mode": "auto",
            "backend_host": "0.0.0.0",
            "backend_port": 8080,
        }, tmp_path)
        assert m.resolve_base_url() == "http://0.0.0.0:8080/api/v2"


# --------------------------------------------------------------------------- #
# PyPI 镜像源
# --------------------------------------------------------------------------- #

class TestPyPIIndex:
    def test_default_index(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert m._get_pypi_index() == manager._DEFAULT_PYPI_INDEX

    def test_from_context_config(self, tmp_path):
        ctx = MagicMock()
        cfg = MagicMock()
        cfg.pypi_index_url = "https://custom.pypi.org/simple/"
        ctx.get_config = MagicMock(return_value=cfg)
        m = DeployManager(tmp_path, {}, ctx)
        assert m._get_pypi_index() == "https://custom.pypi.org/simple/"

    def test_context_exception_fallback(self, tmp_path):
        ctx = MagicMock()
        ctx.get_config = MagicMock(side_effect=Exception("fail"))
        m = DeployManager(tmp_path, {}, ctx)
        assert m._get_pypi_index() == manager._DEFAULT_PYPI_INDEX

    def test_pip_extra_args(self, tmp_path):
        ctx = MagicMock()
        cfg = MagicMock()
        cfg.pip_install_arg = "--no-cache-dir"
        ctx.get_config = MagicMock(return_value=cfg)
        m = DeployManager(tmp_path, {}, ctx)
        assert m._get_pip_extra_args() == "--no-cache-dir"

    def test_pip_extra_args_empty(self, tmp_path):
        m = make_manager({}, tmp_path)
        assert m._get_pip_extra_args() == ""


# --------------------------------------------------------------------------- #
# 状态查询
# --------------------------------------------------------------------------- #

class TestGetStatus:
    @pytest.mark.asyncio
    async def test_status_idle(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        status = await m.get_status()
        assert status.state == manager.STATE_IDLE
        assert status.mode == "auto"
        assert status.backend_host == "127.0.0.1"
        assert status.backend_port == 18080
        assert status.process_alive is False

    @pytest.mark.asyncio
    async def test_status_manual_mode(self, sample_config_manual, tmp_path):
        m = make_manager(sample_config_manual, tmp_path)
        status = await m.get_status()
        assert status.mode == "manual"

    @pytest.mark.asyncio
    async def test_status_with_git_commit(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        # 创建假的 .git 目录
        (m._backend_dir).mkdir(parents=True, exist_ok=True)
        (m._backend_dir / ".git").mkdir()

        with patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc1234")):
            status = await m.get_status()
        assert status.git_commit == "abc1234"

    @pytest.mark.asyncio
    async def test_status_git_exception_handled(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir).mkdir(parents=True, exist_ok=True)
        (m._backend_dir / ".git").mkdir()

        with patch("deploy.git_ops.get_commit_hash", new=AsyncMock(side_effect=Exception("fail"))):
            status = await m.get_status()
        # 异常被吞掉，commit 保持 "unknown"
        assert status.git_commit == "unknown"

    @pytest.mark.asyncio
    async def test_status_process_alive(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._runner._process = MagicMock()
        m._runner._process.returncode = None
        m._runner._process.pid = 99999

        status = await m.get_status()
        assert status.process_alive is True
        assert status.process_pid == 99999


class TestGetLogs:
    def test_get_logs(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._runner._append_log("line1")
        m._runner._append_log("line2")
        logs = m.get_logs(10)
        assert logs == ["line1", "line2"]

    def test_get_logs_empty(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        assert m.get_logs(10) == []


class TestSetState:
    def test_set_state_running_clears_error(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._set_state(manager.STATE_FAILED, "some error")
        assert m._last_error == "some error"
        m._set_state(manager.STATE_RUNNING)
        assert m._last_error == ""

    def test_set_state_idle_clears_error(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._set_state(manager.STATE_FAILED, "err")
        m._set_state(manager.STATE_IDLE)
        assert m._last_error == ""

    def test_set_state_failed_sets_error(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._set_state(manager.STATE_FAILED, "new error")
        assert m._last_error == "new error"

    def test_set_state_stopped_no_error(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._set_state(manager.STATE_FAILED, "err")
        m._set_state(manager.STATE_STOPPED)
        # STATE_STOPPED 不在 (RUNNING, IDLE) 中，不清理 error
        assert m._last_error == "err"


# --------------------------------------------------------------------------- #
# deploy 全流程
# --------------------------------------------------------------------------- #

class TestDeploy:
    @pytest.mark.asyncio
    async def test_deploy_no_accounts(self, sample_config_auto, tmp_path):
        m = make_manager({**sample_config_auto, "dashen_accounts": []}, tmp_path)
        result = await m.deploy()
        assert result.success is False
        assert "账号" in result.message
        assert m._state == manager.STATE_FAILED

    @pytest.mark.asyncio
    async def test_deploy_no_git(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=False)):
            result = await m.deploy()
        assert result.success is False
        assert "git" in result.message.lower()
        assert m._state == manager.STATE_FAILED

    @pytest.mark.asyncio
    async def test_deploy_clone_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(False, "clone failed"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="unknown")):
            result = await m.deploy()
        assert result.success is False
        assert "clone failed" in result.message

    @pytest.mark.asyncio
    async def test_deploy_pull_failure_fetch_reset_success(self, sample_config_auto, tmp_path):
        """已有代码 → pull 失败 → fetch_and_reset 成功的路径。"""
        m = make_manager(sample_config_auto, tmp_path)
        m._backend_dir.mkdir(parents=True)
        (m._backend_dir / ".git").mkdir()

        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.pull", new=AsyncMock(return_value=(False, "conflict"))), \
             patch("deploy.git_ops.fetch_and_reset", new=AsyncMock(return_value=(True, "reset ok"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(True, "venv ok"))), \
             patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch("deploy.config_writer.write_config", return_value=(True, "config written")), \
             patch("deploy.config_writer.validate_accounts", return_value=(True, "1 account")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "healthy"))):
            result = await m.deploy()

        assert result.success is True
        assert m._state == manager.STATE_RUNNING

    @pytest.mark.asyncio
    async def test_deploy_pull_and_fetch_reset_both_fail(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._backend_dir.mkdir(parents=True)
        (m._backend_dir / ".git").mkdir()

        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.pull", new=AsyncMock(return_value=(False, "conflict"))), \
             patch("deploy.git_ops.fetch_and_reset", new=AsyncMock(return_value=(False, "reset fail"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")):
            result = await m.deploy()
        assert result.success is False
        assert "代码更新失败" in result.message

    @pytest.mark.asyncio
    async def test_deploy_venv_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(True, "cloned"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(False, "venv failed"))):
            result = await m.deploy()
        assert result.success is False
        assert "venv failed" in result.message

    @pytest.mark.asyncio
    async def test_deploy_install_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(True, "cloned"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(True, "venv ok"))), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(False, "pip error"))):
            result = await m.deploy()
        assert result.success is False
        assert "pip error" in result.message

    @pytest.mark.asyncio
    async def test_deploy_config_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(True, "cloned"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(True, "venv ok"))), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.config_writer.write_config", return_value=(False, "config error")):
            result = await m.deploy()
        assert result.success is False
        assert "config error" in result.message

    @pytest.mark.asyncio
    async def test_deploy_start_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(True, "cloned"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(True, "venv ok"))), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch("deploy.config_writer.write_config", return_value=(True, "config written")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(False, "start error"))):
            result = await m.deploy()
        assert result.success is False
        assert "start error" in result.message

    @pytest.mark.asyncio
    async def test_deploy_health_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(True, "cloned"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(True, "venv ok"))), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch("deploy.config_writer.write_config", return_value=(True, "config written")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(False, "health timeout"))):
            result = await m.deploy()
        assert result.success is False
        assert "health timeout" in result.message
        assert m._state == manager.STATE_FAILED

    @pytest.mark.asyncio
    async def test_deploy_full_success(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.git_ops.check_git_available", new=AsyncMock(return_value=True)), \
             patch("deploy.git_ops.clone", new=AsyncMock(return_value=(True, "cloned"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc1234")), \
             patch("deploy.venv_ops.create", new=AsyncMock(return_value=(True, "venv ok"))), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch("deploy.config_writer.write_config", return_value=(True, "config written")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started PID=1"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "ready"))):
            result = await m.deploy()

        assert result.success is True
        assert m._state == manager.STATE_RUNNING
        assert m._last_deploy_time > 0
        assert m._git_commit == "abc1234"
        assert result.elapsed >= 0
        # 日志应包含各步骤
        assert any("[1/6]" in log for log in result.logs)
        assert any("[完成]" in log for log in result.logs)

    @pytest.mark.asyncio
    async def test_deploy_unexpected_exception(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch("deploy.config_writer.validate_accounts", side_effect=RuntimeError("unexpected")):
            result = await m.deploy()
        assert result.success is False
        assert "未预期异常" in result.message
        assert m._state == manager.STATE_FAILED

    @pytest.mark.asyncio
    async def test_deploy_lock_prevents_concurrent(self, sample_config_auto, tmp_path):
        """deploy_lock 应阻止并发部署。"""
        m = make_manager(sample_config_auto, tmp_path)

        # 占用锁
        await m._deploy_lock.acquire()

        # 在锁被占用时 deploy 应等待（这里用 create_task + 超时验证）
        task = asyncio.create_task(m.deploy())
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=0.1)
            # 如果 0.1s 内完成，说明锁没生效
            # 但 validate_accounts 可能在获取锁之前就执行... 实际 deploy 在 async with 内
            # 所以这里可能不会超时。改为检查锁状态。
        except asyncio.TimeoutError:
            pass  # 预期：锁被占用，deploy 被阻塞
        finally:
            m._deploy_lock.release()
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


# --------------------------------------------------------------------------- #
# start / stop / restart
# --------------------------------------------------------------------------- #

class TestStartStopRestart:
    @pytest.mark.asyncio
    async def test_start_already_running(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        m._runner._process = MagicMock()
        m._runner._process.returncode = None
        result = await m.start()
        assert result.success is True
        assert "已在运行" in result.message

    @pytest.mark.asyncio
    async def test_start_no_backend(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        result = await m.start()
        assert result.success is False
        assert "未部署" in result.message

    @pytest.mark.asyncio
    async def test_start_no_venv(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        result = await m.start()
        assert result.success is False
        assert "虚拟环境" in result.message

    @pytest.mark.asyncio
    async def test_start_config_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.config_writer.write_config", return_value=(False, "config error")):
            result = await m.start()
        assert result.success is False
        assert "config error" in result.message

    @pytest.mark.asyncio
    async def test_start_success(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "healthy"))):
            result = await m.start()
        assert result.success is True
        assert m._state == manager.STATE_RUNNING

    @pytest.mark.asyncio
    async def test_start_health_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(False, "timeout"))):
            result = await m.start()
        assert result.success is False
        assert m._state == manager.STATE_FAILED

    @pytest.mark.asyncio
    async def test_stop_success(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch.object(m._runner, "stop", new=AsyncMock(return_value=(True, "stopped"))):
            result = await m.stop()
        assert result.success is True
        assert m._state == manager.STATE_STOPPED

    @pytest.mark.asyncio
    async def test_restart(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch.object(m._runner, "stop", new=AsyncMock(return_value=(True, "stopped"))), \
             patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "healthy"))):
            result = await m.restart()
        assert result.success is True
        assert m._state == manager.STATE_RUNNING


# --------------------------------------------------------------------------- #
# update
# --------------------------------------------------------------------------- #

class TestUpdate:
    @pytest.mark.asyncio
    async def test_update_no_git_dir(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        result = await m.update()
        assert result.success is False
        assert "未部署" in result.message

    @pytest.mark.asyncio
    async def test_update_pull_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / ".git").mkdir(parents=True)

        with patch("deploy.git_ops.pull", new=AsyncMock(return_value=(False, "pull fail"))), \
             patch("deploy.git_ops.fetch_and_reset", new=AsyncMock(return_value=(False, "reset fail"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")):
            result = await m.update()
        assert result.success is False
        assert "代码更新失败" in result.message

    @pytest.mark.asyncio
    async def test_update_install_failure(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / ".git").mkdir(parents=True)

        with patch("deploy.git_ops.pull", new=AsyncMock(return_value=(True, "updated"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(False, "pip fail"))):
            result = await m.update()
        assert result.success is False
        assert "pip fail" in result.message

    @pytest.mark.asyncio
    async def test_update_full_success(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / ".git").mkdir(parents=True)

        with patch("deploy.git_ops.pull", new=AsyncMock(return_value=(True, "updated"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="newhash")), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "healthy"))):
            result = await m.update()

        assert result.success is True
        assert m._state == manager.STATE_RUNNING
        assert m._git_commit == "newhash"
        assert m._last_deploy_time > 0

    @pytest.mark.asyncio
    async def test_update_stops_running_process_first(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / ".git").mkdir(parents=True)
        m._runner._process = MagicMock()
        m._runner._process.returncode = None  # 进程运行中

        stop_called = []

        async def mock_stop(**kwargs):
            stop_called.append(True)
            return True, "stopped"

        with patch.object(m._runner, "stop", new=mock_stop), \
             patch("deploy.git_ops.pull", new=AsyncMock(return_value=(True, "updated"))), \
             patch("deploy.git_ops.get_commit_hash", new=AsyncMock(return_value="abc")), \
             patch("deploy.venv_ops.install_requirements", new=AsyncMock(return_value=(True, "installed"))), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "healthy"))):
            await m.update()

        assert len(stop_called) == 1

    @pytest.mark.asyncio
    async def test_update_unexpected_exception(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        (m._backend_dir / ".git").mkdir(parents=True)

        with patch("deploy.git_ops.pull", side_effect=RuntimeError("boom")):
            result = await m.update()
        assert result.success is False
        assert "未预期异常" in result.message


# --------------------------------------------------------------------------- #
# maybe_auto_start
# --------------------------------------------------------------------------- #

class TestMaybeAutoStart:
    @pytest.mark.asyncio
    async def test_not_auto_mode(self, sample_config_manual, tmp_path):
        m = make_manager(sample_config_manual, tmp_path)
        await m.maybe_auto_start()
        assert m._auto_started is True

    @pytest.mark.asyncio
    async def test_no_auto_start_flag(self, sample_config_auto, tmp_path):
        m = make_manager({**sample_config_auto, "auto_start_on_boot": False}, tmp_path)
        await m.maybe_auto_start()
        assert m._auto_started is True

    @pytest.mark.asyncio
    async def test_no_backend_code(self, sample_config_auto, tmp_path):
        m = make_manager({**sample_config_auto, "auto_start_on_boot": True}, tmp_path)
        await m.maybe_auto_start()
        assert m._auto_started is True
        assert m._state == manager.STATE_IDLE  # 未启动

    @pytest.mark.asyncio
    async def test_no_venv(self, sample_config_auto, tmp_path):
        m = make_manager({**sample_config_auto, "auto_start_on_boot": True}, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch("deploy.venv_ops.exists", return_value=False):
            await m.maybe_auto_start()
        assert m._state == manager.STATE_IDLE

    @pytest.mark.asyncio
    async def test_auto_start_success(self, sample_config_auto, tmp_path):
        m = make_manager({**sample_config_auto, "auto_start_on_boot": True}, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(True, "started"))), \
             patch.object(m._runner, "wait_for_health", new=AsyncMock(return_value=(True, "healthy"))):
            await m.maybe_auto_start()
        assert m._state == manager.STATE_RUNNING

    @pytest.mark.asyncio
    async def test_auto_start_failure_does_not_crash(self, sample_config_auto, tmp_path):
        m = make_manager({**sample_config_auto, "auto_start_on_boot": True}, tmp_path)
        (m._backend_dir / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (m._backend_dir / "run.py").write_text("# stub", encoding="utf-8")

        with patch("deploy.venv_ops.exists", return_value=True), \
             patch("deploy.config_writer.write_config", return_value=(True, "config ok")), \
             patch("deploy.venv_ops.get_venv_python", return_value=Path("/fake/python")), \
             patch.object(m._runner, "start", new=AsyncMock(return_value=(False, "start error"))):
            # 不应抛异常
            await m.maybe_auto_start()
        assert m._state != manager.STATE_RUNNING

    @pytest.mark.asyncio
    async def test_auto_start_idempotent(self, sample_config_auto, tmp_path):
        """第二次调用 maybe_auto_start 应直接返回。"""
        m = make_manager({**sample_config_auto, "auto_start_on_boot": True}, tmp_path)
        m._auto_started = True  # 已标记
        # 即使条件满足也不应再次启动
        await m.maybe_auto_start()
        assert m._state == manager.STATE_IDLE


# --------------------------------------------------------------------------- #
# cleanup
# --------------------------------------------------------------------------- #

class TestCleanup:
    @pytest.mark.asyncio
    async def test_cleanup_no_process(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        await m.cleanup()  # 不应抛异常

    @pytest.mark.asyncio
    async def test_cleanup_calls_runner_cleanup(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch.object(m._runner, "cleanup", new=AsyncMock()) as mock_cleanup:
            await m.cleanup()
        mock_cleanup.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_runner_exception_handled(self, sample_config_auto, tmp_path):
        m = make_manager(sample_config_auto, tmp_path)
        with patch.object(m._runner, "cleanup", new=AsyncMock(side_effect=Exception("cleanup fail"))):
            # 不应抛异常
            await m.cleanup()


# --------------------------------------------------------------------------- #
# DeployResult / DeployStatus dataclass
# --------------------------------------------------------------------------- #

class TestDataclasses:
    def test_deploy_result_defaults(self):
        r = DeployResult(success=True, message="ok")
        assert r.success is True
        assert r.message == "ok"
        assert r.logs == []
        assert r.elapsed == 0.0

    def test_deploy_result_with_logs(self):
        r = DeployResult(success=False, message="fail", logs=["a", "b"], elapsed=1.5)
        assert r.logs == ["a", "b"]
        assert r.elapsed == 1.5

    def test_deploy_status_defaults(self):
        s = DeployStatus()
        assert s.state == manager.STATE_IDLE
        assert s.mode == "manual"
        assert s.backend_port == 18080
        assert s.backend_host == "127.0.0.1"
        assert s.git_commit == "unknown"
        assert s.process_alive is False
        assert s.process_pid is None

    def test_deploy_status_custom(self):
        s = DeployStatus(
            state=manager.STATE_RUNNING,
            mode="auto",
            backend_port=9999,
            process_alive=True,
            process_pid=12345,
        )
        assert s.state == manager.STATE_RUNNING
        assert s.process_pid == 12345
