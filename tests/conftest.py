"""共享 fixtures 与路径设置。

将插件根目录加入 sys.path，使 `import deploy.xxx` 可直接工作。
"""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

# 插件根目录（tests/ 的父目录）
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))


class FakeAsyncProcess:
    """模拟 asyncio.subprocess.Process，用于测试子进程封装。

    支持 communicate / wait / send_signal / kill / readline 等异步接口。
    """

    def __init__(
        self,
        returncode: int = 0,
        stdout: bytes = b"",
        stderr: bytes = b"",
        pid: int = 12345,
        stdout_lines: list[bytes] | None = None,
        wait_delay: float = 0.0,
    ):
        self.returncode = returncode
        self._stdout_bytes = stdout
        self._stderr_bytes = stderr
        self.pid = pid
        self._stdout_lines = stdout_lines or []
        self._line_idx = 0
        self._wait_delay = wait_delay
        self._killed = False

        # stdout stream（用于 ProcessRunner 的 readline 循环）
        self.stdout = MagicMock()

        async def _readline():
            if self._line_idx < len(self._stdout_lines):
                line = self._stdout_lines[self._line_idx]
                self._line_idx += 1
                return line
            return b""
        self.stdout.readline = _readline

    async def communicate(self):
        import asyncio
        if self._wait_delay:
            await asyncio.sleep(self._wait_delay)
        return self._stdout_bytes, self._stderr_bytes

    async def wait(self):
        import asyncio
        if self._wait_delay:
            await asyncio.sleep(self._wait_delay)
        return self.returncode

    def send_signal(self, sig):
        self._killed = True

    def kill(self):
        self._killed = True
        self.returncode = -9

    def terminate(self):
        self._killed = True


@pytest.fixture
def fake_process_factory():
    """返回 FakeAsyncProcess 工厂，便于各测试定制返回值。"""
    return FakeAsyncProcess


@pytest.fixture
def tmp_backend_dir(tmp_path):
    """临时后端目录，含 run.py 和 config/ 占位。"""
    backend = tmp_path / "overstats_backend"
    backend.mkdir()
    (backend / "run.py").write_text("# stub", encoding="utf-8")
    (backend / "config").mkdir()
    return backend


@pytest.fixture
def sample_config_auto():
    """auto 模式的完整配置样本。"""
    return {
        "deploy_mode": "auto",
        "overstats_api_url": "http://127.0.0.1:18080/api/v2",
        "backend_repo_url": "https://github.com/test/Overstats.git",
        "backend_host": "127.0.0.1",
        "backend_port": 18080,
        "auto_start_on_boot": False,
        "dashen_accounts": [
            {"name": "test_user", "role_id": 100001, "token": "abc_token_123"},
        ],
        "ow_esports_api_key": "esports_key_456",
        "analysis_base_url": "https://ai.example.com/v1",
        "analysis_api_key": "ai_key_789",
        "analysis_model": "gpt-4o",
        "analysis_persona_prompt": "你是锐评助手",
        "dashen_dts": 2026,
        "dashen_server": 1,
        "dashen_international_proxy": "",
    }


@pytest.fixture
def sample_config_manual():
    """manual 模式配置样本。"""
    return {
        "deploy_mode": "manual",
        "overstats_api_url": "http://192.168.1.100:18080/api/v2",
    }
