"""git_ops 模块单元测试。

覆盖：_run_git、check_git_available、clone、pull、fetch_and_reset、
get_commit_hash、is_inside_repo、get_remote_url。
通过 mock asyncio.create_subprocess_exec 模拟 git 命令执行。
"""
import asyncio
from unittest.mock import patch, AsyncMock

import pytest

from deploy import git_ops


async def _mock_subprocess(returncode=0, stdout=b"", stderr=b"", delay=0.0):
    """创建 mock 的 create_subprocess_exec 返回值。"""
    proc = AsyncMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(stdout, stderr))
    proc.pid = 12345
    if delay:
        async def _slow_communicate():
            await asyncio.sleep(delay)
            return stdout, stderr
        proc.communicate = _slow_communicate
    return proc


# --------------------------------------------------------------------------- #
# _creationflags
# --------------------------------------------------------------------------- #

class TestCreationFlags:
    def test_returns_int(self):
        result = git_ops._creationflags()
        assert isinstance(result, int)


# --------------------------------------------------------------------------- #
# _run_git
# --------------------------------------------------------------------------- #

class TestRunGit:
    @pytest.mark.asyncio
    async def test_success(self):
        proc = await _mock_subprocess(0, b"output", b"")
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            rc, stdout, stderr = await git_ops._run_git(["--version"])
        assert rc == 0
        assert stdout == "output"
        assert stderr == ""

    @pytest.mark.asyncio
    async def test_git_not_found(self):
        with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError()):
            rc, stdout, stderr = await git_ops._run_git(["--version"])
        assert rc == 127
        assert "not found" in stderr

    @pytest.mark.asyncio
    async def test_generic_exception(self):
        with patch("asyncio.create_subprocess_exec", side_effect=OSError("boom")):
            rc, stdout, stderr = await git_ops._run_git(["--version"])
        assert rc == 1
        assert "boom" in stderr

    @pytest.mark.asyncio
    async def test_timeout(self):
        proc = await _mock_subprocess(0, b"", b"", delay=10.0)
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            with patch("asyncio.wait_for", side_effect=asyncio.TimeoutError()):
                rc, stdout, stderr = await git_ops._run_git(["pull"], timeout=0.01)
        assert rc == 124
        assert "timed out" in stderr

    @pytest.mark.asyncio
    async def test_strips_whitespace(self):
        proc = await _mock_subprocess(0, b"  output  \n", b"  err  \n")
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            rc, stdout, stderr = await git_ops._run_git(["log"])
        assert stdout == "output"
        assert stderr == "err"

    @pytest.mark.asyncio
    async def test_none_returncode_defaults_to_1(self):
        proc = await _mock_subprocess()
        proc.returncode = None
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            rc, _, _ = await git_ops._run_git(["status"])
        assert rc == 1


# --------------------------------------------------------------------------- #
# check_git_available
# --------------------------------------------------------------------------- #

class TestCheckGitAvailable:
    @pytest.mark.asyncio
    async def test_git_available(self):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "git version 2.0", ""))):
            assert await git_ops.check_git_available() is True

    @pytest.mark.asyncio
    async def test_git_not_available(self):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(127, "", "not found"))):
            assert await git_ops.check_git_available() is False

    @pytest.mark.asyncio
    async def test_git_error(self):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(1, "", "error"))):
            assert await git_ops.check_git_available() is False


# --------------------------------------------------------------------------- #
# clone
# --------------------------------------------------------------------------- #

class TestClone:
    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        target = tmp_path / "repo"
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "", ""))):
            ok, msg = await git_ops.clone("https://github.com/test/repo.git", target)
        assert ok is True
        assert "克隆成功" in msg

    @pytest.mark.asyncio
    async def test_target_exists_non_empty(self, tmp_path):
        target = tmp_path / "repo"
        target.mkdir()
        (target / "file.txt").write_text("content")
        ok, msg = await git_ops.clone("https://github.com/test/repo.git", target)
        assert ok is False
        assert "已存在" in msg

    @pytest.mark.asyncio
    async def test_target_empty_dir_ok(self, tmp_path):
        target = tmp_path / "repo"
        target.mkdir()  # 空目录
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "", ""))):
            ok, _ = await git_ops.clone("https://github.com/test/repo.git", target)
        assert ok is True

    @pytest.mark.asyncio
    async def test_git_not_found(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(127, "", "not found"))):
            ok, msg = await git_ops.clone("https://github.com/test/repo.git", tmp_path / "repo")
        assert ok is False
        assert "git" in msg.lower()

    @pytest.mark.asyncio
    async def test_clone_failure(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(1, "", "fatal: repository not found"))):
            ok, msg = await git_ops.clone("https://github.com/test/repo.git", tmp_path / "repo")
        assert ok is False
        assert "not found" in msg

    @pytest.mark.asyncio
    async def test_creates_parent_dir(self, tmp_path):
        target = tmp_path / "a" / "b" / "repo"
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "", ""))):
            await git_ops.clone("https://github.com/test/repo.git", target)
        assert target.parent.exists()


# --------------------------------------------------------------------------- #
# pull
# --------------------------------------------------------------------------- #

class TestPull:
    @pytest.mark.asyncio
    async def test_success_with_output(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "Updating abc..def", ""))):
            ok, msg = await git_ops.pull(tmp_path)
        assert ok is True
        assert "Updating" in msg

    @pytest.mark.asyncio
    async def test_success_empty_output(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "", ""))):
            ok, msg = await git_ops.pull(tmp_path)
        assert ok is True
        assert "最新" in msg

    @pytest.mark.asyncio
    async def test_git_not_found(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(127, "", "not found"))):
            ok, msg = await git_ops.pull(tmp_path)
        assert ok is False
        assert "git" in msg.lower()

    @pytest.mark.asyncio
    async def test_pull_conflict(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(1, "", "merge conflict"))):
            ok, msg = await git_ops.pull(tmp_path)
        assert ok is False
        assert "conflict" in msg


# --------------------------------------------------------------------------- #
# fetch_and_reset
# --------------------------------------------------------------------------- #

class TestFetchAndReset:
    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        call_count = 0

        async def mock_run_git(args, **kwargs):
            nonlocal call_count
            call_count += 1
            if "fetch" in args:
                return 0, "", ""
            return 0, "HEAD is now at abc", ""

        with patch.object(git_ops, "_run_git", new=mock_run_git):
            ok, msg = await git_ops.fetch_and_reset(tmp_path)
        assert ok is True
        assert "重置" in msg or "abc" in msg
        assert call_count == 2

    @pytest.mark.asyncio
    async def test_fetch_failure(self, tmp_path):
        async def mock_run_git(args, **kwargs):
            if "fetch" in args:
                return 1, "", "fetch failed"
            return 0, "", ""

        with patch.object(git_ops, "_run_git", new=mock_run_git):
            ok, msg = await git_ops.fetch_and_reset(tmp_path)
        assert ok is False
        assert "fetch" in msg

    @pytest.mark.asyncio
    async def test_reset_failure(self, tmp_path):
        async def mock_run_git(args, **kwargs):
            if "fetch" in args:
                return 0, "", ""
            return 1, "", "reset failed"

        with patch.object(git_ops, "_run_git", new=mock_run_git):
            ok, msg = await git_ops.fetch_and_reset(tmp_path)
        assert ok is False
        assert "reset" in msg

    @pytest.mark.asyncio
    async def test_empty_stderr_uses_default_msg(self, tmp_path):
        async def mock_run_git(args, **kwargs):
            if "fetch" in args:
                return 1, "", ""
            return 0, "", ""

        with patch.object(git_ops, "_run_git", new=mock_run_git):
            ok, msg = await git_ops.fetch_and_reset(tmp_path)
        assert ok is False
        assert "fetch" in msg


# --------------------------------------------------------------------------- #
# get_commit_hash
# --------------------------------------------------------------------------- #

class TestGetCommitHash:
    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "abc1234", ""))):
            result = await git_ops.get_commit_hash(tmp_path)
        assert result == "abc1234"

    @pytest.mark.asyncio
    async def test_failure_returns_unknown(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(1, "", "error"))):
            result = await git_ops.get_commit_hash(tmp_path)
        assert result == "unknown"

    @pytest.mark.asyncio
    async def test_empty_stdout_returns_unknown(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "", ""))):
            result = await git_ops.get_commit_hash(tmp_path)
        assert result == "unknown"


# --------------------------------------------------------------------------- #
# is_inside_repo
# --------------------------------------------------------------------------- #

class TestIsInsideRepo:
    @pytest.mark.asyncio
    async def test_true(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "true", ""))):
            assert await git_ops.is_inside_repo(tmp_path) is True

    @pytest.mark.asyncio
    async def test_false(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(128, "", "not a repo"))):
            assert await git_ops.is_inside_repo(tmp_path) is False


# --------------------------------------------------------------------------- #
# get_remote_url
# --------------------------------------------------------------------------- #

class TestGetRemoteUrl:
    @pytest.mark.asyncio
    async def test_success(self, tmp_path):
        url = "https://github.com/test/repo.git"
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, url, ""))):
            result = await git_ops.get_remote_url(tmp_path)
        assert result == url

    @pytest.mark.asyncio
    async def test_failure_empty(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(1, "", "error"))):
            result = await git_ops.get_remote_url(tmp_path)
        assert result == ""

    @pytest.mark.asyncio
    async def test_strips_whitespace(self, tmp_path):
        with patch.object(git_ops, "_run_git", new=AsyncMock(return_value=(0, "  https://github.com/test/repo.git  \n", ""))):
            result = await git_ops.get_remote_url(tmp_path)
        assert result == "https://github.com/test/repo.git"
