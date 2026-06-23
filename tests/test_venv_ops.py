"""venv_ops 模块单元测试。

覆盖：get_venv_python、get_venv_pip、exists、create、upgrade_pip、
install_requirements、pip_show。
通过 mock asyncio.create_subprocess_exec 和 Path.exists 模拟。
"""
import os
import sys
from unittest.mock import patch, AsyncMock, MagicMock
from pathlib import Path

import pytest

from deploy import venv_ops


# --------------------------------------------------------------------------- #
# get_venv_python / get_venv_pip
# --------------------------------------------------------------------------- #

class TestVenvPaths:
    def test_python_unix(self):
        with patch.object(sys, "platform", "linux"):
            result = venv_ops.get_venv_python("/fake/venv")
        assert result.as_posix() == "/fake/venv/bin/python"

    def test_python_windows(self):
        with patch.object(sys, "platform", "win32"):
            result = venv_ops.get_venv_python("C:\\fake\\venv")
        assert "Scripts" in str(result)
        assert "python.exe" in str(result)

    def test_pip_unix(self):
        with patch.object(sys, "platform", "linux"):
            result = venv_ops.get_venv_pip("/fake/venv")
        assert result.as_posix() == "/fake/venv/bin/pip"

    def test_pip_windows(self):
        with patch.object(sys, "platform", "win32"):
            result = venv_ops.get_venv_pip("C:\\fake\\venv")
        assert "Scripts" in str(result)
        assert "pip.exe" in str(result)


# --------------------------------------------------------------------------- #
# exists
# --------------------------------------------------------------------------- #

class TestExists:
    def test_exists_true(self):
        with patch.object(Path, "exists", return_value=True):
            assert venv_ops.exists("/fake/venv") is True

    def test_exists_false(self):
        with patch.object(Path, "exists", return_value=False):
            assert venv_ops.exists("/fake/venv") is False


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #

class TestCreate:
    @pytest.mark.asyncio
    async def test_already_exists(self, tmp_path):
        with patch.object(venv_ops, "exists", return_value=True):
            ok, msg = await venv_ops.create(tmp_path / "venv")
        assert ok is True
        assert "已存在" in msg

    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        venv_path = tmp_path / "venv"

        async def mock_run_subprocess(cmd, **kwargs):
            return 0, "", ""

        with patch.object(venv_ops, "exists", side_effect=[False, True]), \
             patch.object(venv_ops, "_run_subprocess", new=mock_run_subprocess):
            ok, msg = await venv_ops.create(venv_path)
        assert ok is True
        assert "成功" in msg

    @pytest.mark.asyncio
    async def test_venv_creation_failure(self, tmp_path):
        async def mock_run_subprocess(cmd, **kwargs):
            return 1, "", "venv error"

        with patch.object(venv_ops, "exists", return_value=False), \
             patch.object(venv_ops, "_run_subprocess", new=mock_run_subprocess):
            ok, msg = await venv_ops.create(tmp_path / "venv")
        assert ok is False
        assert "venv error" in msg

    @pytest.mark.asyncio
    async def test_python_not_found_after_creation(self, tmp_path):
        async def mock_run_subprocess(cmd, **kwargs):
            return 0, "", ""

        with patch.object(venv_ops, "exists", side_effect=[False, False]), \
             patch.object(venv_ops, "_run_subprocess", new=mock_run_subprocess):
            ok, msg = await venv_ops.create(tmp_path / "venv")
        assert ok is False
        assert "python" in msg.lower()

    @pytest.mark.asyncio
    async def test_creates_parent_dir(self, tmp_path):
        venv_path = tmp_path / "a" / "b" / "venv"

        async def mock_run_subprocess(cmd, **kwargs):
            return 0, "", ""

        with patch.object(venv_ops, "exists", side_effect=[False, True]), \
             patch.object(venv_ops, "_run_subprocess", new=mock_run_subprocess):
            await venv_ops.create(venv_path)
        assert venv_path.parent.exists()


# --------------------------------------------------------------------------- #
# upgrade_pip
# --------------------------------------------------------------------------- #

class TestUpgradePip:
    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(0, "", ""))):
            ok, msg = await venv_ops.upgrade_pip(tmp_path)
        assert ok is True
        assert "升级" in msg

    @pytest.mark.asyncio
    async def test_failure_ignored(self, tmp_path):
        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(1, "", "pip error"))):
            ok, msg = await venv_ops.upgrade_pip(tmp_path)
        # 升级失败不致命，仍返回 True
        assert ok is True
        assert "忽略" in msg


# --------------------------------------------------------------------------- #
# install_requirements
# --------------------------------------------------------------------------- #

class TestInstallRequirements:
    @pytest.mark.asyncio
    async def test_no_requirements_file(self, tmp_path):
        ok, msg = await venv_ops.install_requirements(tmp_path / "venv", tmp_path / "nonexistent.txt")
        assert ok is False
        assert "不存在" in msg

    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        req_file = tmp_path / "requirements.txt"
        req_file.write_text("httpx\n", encoding="utf-8")

        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(0, "", ""))):
            ok, msg = await venv_ops.install_requirements(tmp_path / "venv", req_file)
        assert ok is True
        assert "完成" in msg

    @pytest.mark.asyncio
    async def test_failure(self, tmp_path):
        req_file = tmp_path / "requirements.txt"
        req_file.write_text("httpx\n", encoding="utf-8")

        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(1, "", "install error"))):
            ok, msg = await venv_ops.install_requirements(tmp_path / "venv", req_file)
        assert ok is False
        assert "install error" in msg

    @pytest.mark.asyncio
    async def test_with_index_url(self, tmp_path):
        req_file = tmp_path / "requirements.txt"
        req_file.write_text("httpx\n", encoding="utf-8")

        captured_cmd = []

        async def mock_run_subprocess(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return 0, "", ""

        with patch.object(venv_ops, "_run_subprocess", new=mock_run_subprocess):
            await venv_ops.install_requirements(
                tmp_path / "venv", req_file,
                index_url="https://mirrors.aliyun.com/pypi/simple/",
            )
        assert "-i" in captured_cmd
        assert "https://mirrors.aliyun.com/pypi/simple/" in captured_cmd

    @pytest.mark.asyncio
    async def test_with_extra_args(self, tmp_path):
        req_file = tmp_path / "requirements.txt"
        req_file.write_text("httpx\n", encoding="utf-8")

        captured_cmd = []

        async def mock_run_subprocess(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return 0, "", ""

        with patch.object(venv_ops, "_run_subprocess", new=mock_run_subprocess):
            await venv_ops.install_requirements(
                tmp_path / "venv", req_file,
                extra_args="--no-cache-dir",
            )
        assert "--no-cache-dir" in captured_cmd

    @pytest.mark.asyncio
    async def test_failure_no_stderr(self, tmp_path):
        req_file = tmp_path / "requirements.txt"
        req_file.write_text("httpx\n", encoding="utf-8")

        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(1, "", ""))):
            ok, msg = await venv_ops.install_requirements(tmp_path / "venv", req_file)
        assert ok is False
        assert "退出码" in msg


# --------------------------------------------------------------------------- #
# pip_show
# --------------------------------------------------------------------------- #

class TestPipShow:
    @pytest.mark.asyncio
    async def test_installed(self, tmp_path):
        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(0, "", ""))):
            result = await venv_ops.pip_show(tmp_path, "httpx")
        assert result is True

    @pytest.mark.asyncio
    async def test_not_installed(self, tmp_path):
        with patch.object(venv_ops, "_run_subprocess", new=AsyncMock(return_value=(1, "", ""))):
            result = await venv_ops.pip_show(tmp_path, "nonexistent_pkg")
        assert result is False
