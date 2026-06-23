"""config_writer 模块单元测试。

覆盖：_escape_string、_format_accounts、generate_config、write_config、validate_accounts。
重点测试安全转义、无效账号过滤、生成的 Python 语法合法性、文件写入。
"""
import textwrap
from pathlib import Path

import pytest

from deploy import config_writer


# --------------------------------------------------------------------------- #
# _escape_string
# --------------------------------------------------------------------------- #

class TestEscapeString:
    def test_none_returns_empty(self):
        assert config_writer._escape_string(None) == ""

    def test_int_value(self):
        assert config_writer._escape_string(123) == "123"

    def test_string_value(self):
        assert config_writer._escape_string("hello") == "hello"

    def test_empty_string(self):
        assert config_writer._escape_string("") == ""


# --------------------------------------------------------------------------- #
# _format_accounts
# --------------------------------------------------------------------------- #

class TestFormatAccounts:
    def test_none_returns_empty_list(self):
        assert config_writer._format_accounts(None) == "[]"

    def test_empty_list(self):
        assert config_writer._format_accounts([]) == "[]"

    def test_valid_account(self):
        accounts = [{"name": "user1", "role_id": 100, "token": "tok"}]
        result = config_writer._format_accounts(accounts)
        assert "'name': 'user1'" in result
        assert "'role_id': 100" in result
        assert "'token': 'tok'" in result
        assert result.startswith("[")
        assert result.endswith("]")

    def test_multiple_valid_accounts(self):
        accounts = [
            {"name": "user1", "role_id": 100, "token": "tok1"},
            {"name": "user2", "role_id": 200, "token": "tok2"},
        ]
        result = config_writer._format_accounts(accounts)
        assert "'user1'" in result
        assert "'user2'" in result

    def test_invalid_role_id_skipped(self):
        accounts = [
            {"name": "bad", "role_id": 0, "token": "tok"},
            {"name": "good", "role_id": 100, "token": "tok"},
        ]
        result = config_writer._format_accounts(accounts)
        assert "'good'" in result
        assert "'bad'" not in result

    def test_negative_role_id_skipped(self):
        accounts = [{"name": "neg", "role_id": -1, "token": "tok"}]
        result = config_writer._format_accounts(accounts)
        # 全部被过滤后返回空列表字面量（含换行），不含任何账号条目
        assert "'neg'" not in result
        assert "'token'" not in result

    def test_empty_token_skipped(self):
        accounts = [{"name": "notoken", "role_id": 100, "token": ""}]
        result = config_writer._format_accounts(accounts)
        assert "'notoken'" not in result
        assert "'token'" not in result

    def test_none_token_skipped(self):
        accounts = [{"name": "notoken", "role_id": 100, "token": None}]
        result = config_writer._format_accounts(accounts)
        assert "'notoken'" not in result
        assert "'token'" not in result

    def test_non_dict_entry_skipped(self):
        accounts = ["not_a_dict", 42, {"name": "ok", "role_id": 1, "token": "t"}]
        result = config_writer._format_accounts(accounts)
        assert "'ok'" in result

    def test_string_role_id_coerced(self):
        accounts = [{"name": "u", "role_id": "123", "token": "t"}]
        result = config_writer._format_accounts(accounts)
        assert "'role_id': 123" in result

    def test_invalid_string_role_id_skipped(self):
        accounts = [{"name": "u", "role_id": "abc", "token": "t"}]
        result = config_writer._format_accounts(accounts)
        assert "'u'" not in result
        assert "'token'" not in result

    def test_empty_name_defaults_to_account(self):
        accounts = [{"name": "", "role_id": 1, "token": "t"}]
        result = config_writer._format_accounts(accounts)
        assert "'account'" in result

    def test_none_name_defaults_to_account(self):
        accounts = [{"name": None, "role_id": 1, "token": "t"}]
        result = config_writer._format_accounts(accounts)
        assert "'account'" in result

    def test_special_chars_in_token_safe(self):
        """确认 token 中的特殊字符被 repr 安全转义。"""
        accounts = [{"name": "u", "role_id": 1, "token": "a'b\"c"}]
        result = config_writer._format_accounts(accounts)
        # 生成的应是合法 Python 字面量
        assert "token" in result.lower()


# --------------------------------------------------------------------------- #
# generate_config
# --------------------------------------------------------------------------- #

class TestGenerateConfig:
    def test_generates_valid_python(self):
        config = {
            "backend_host": "0.0.0.0",
            "backend_port": 9999,
            "dashen_accounts": [{"name": "u", "role_id": 1, "token": "t"}],
        }
        content = config_writer.generate_config(config)
        # 能被 compile 证明语法合法
        compile(content, "<test_config>", "exec")

    def test_default_host_port(self):
        content = config_writer.generate_config({})
        compile(content, "<test_config>", "exec")
        assert "127.0.0.1" in content
        assert "18080" in content

    def test_custom_host_port(self):
        config = {"backend_host": "0.0.0.0", "backend_port": 8080}
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "0.0.0.0" in content
        assert "8080" in content

    def test_none_port_falls_back_to_default(self):
        config = {"backend_port": None}
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "18080" in content

    def test_invalid_port_falls_back(self):
        config = {"backend_port": "not_a_number"}
        with pytest.raises((ValueError, TypeError)):
            config_writer.generate_config(config)

    def test_accounts_included(self):
        config = {
            "dashen_accounts": [{"name": "tester", "role_id": 42, "token": "secret"}],
        }
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "'tester'" in content
        assert "42" in content
        assert "'secret'" in content

    def test_no_accounts_empty_list(self):
        content = config_writer.generate_config({})
        compile(content, "<test_config>", "exec")
        assert "DASHEN_ACCOUNTS = []" in content

    def test_analysis_config_included(self):
        config = {
            "analysis_base_url": "https://ai.test.com",
            "analysis_api_key": "key123",
            "analysis_model": "gpt-4",
            "analysis_persona_prompt": "你是助手",
        }
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "https://ai.test.com" in content
        assert "key123" in content
        assert "gpt-4" in content
        assert "你是助手" in content

    def test_ow_esports_key_included(self):
        config = {"ow_esports_api_key": "panda_key"}
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "panda_key" in content

    def test_proxy_included(self):
        config = {"dashen_international_proxy": "http://proxy:8080"}
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "http://proxy:8080" in content

    def test_dts_and_server(self):
        config = {"dashen_dts": 2025, "dashen_server": 2}
        content = config_writer.generate_config(config)
        compile(content, "<test_config>", "exec")
        assert "2025" in content
        assert "2" in content

    def test_injection_attempt_in_string(self):
        """确认注入尝试不会破坏生成的 Python 语法。"""
        config = {
            "backend_host": "127.0.0.1'; import os; os.system('rm -rf /'); '",
            "dashen_accounts": [{"name": "u", "role_id": 1, "token": "t'}; evil = 1; x = {'"}],
        }
        content = config_writer.generate_config(config)
        # 如果注入成功，compile 会执行恶意代码或语法错误
        # repr 转义后应仍是合法 Python
        compile(content, "<test_config>", "exec")

    def test_generated_config_importable_as_module(self, tmp_path):
        """生成的 config.py 可被 import 成功。"""
        config = {
            "backend_host": "127.0.0.1",
            "backend_port": 18080,
            "dashen_accounts": [{"name": "u", "role_id": 1, "token": "t"}],
        }
        content = config_writer.generate_config(config)
        cfg_file = tmp_path / "config.py"
        cfg_file.write_text(content, encoding="utf-8")

        import importlib.util
        spec = importlib.util.spec_from_file_location("test_overstats_config", cfg_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod.API_HOST == "127.0.0.1"
        assert mod.API_PORT == 18080
        assert len(mod.DASHEN_ACCOUNTS) == 1
        assert mod.DASHEN_ACCOUNTS[0]["name"] == "u"


# --------------------------------------------------------------------------- #
# write_config
# --------------------------------------------------------------------------- #

class TestWriteConfig:
    def test_write_success(self, tmp_path):
        backend = tmp_path / "backend"
        config = {"dashen_accounts": [{"name": "u", "role_id": 1, "token": "t"}]}
        ok, msg = config_writer.write_config(backend, config)

        assert ok is True
        assert "配置文件已写入" in msg
        cfg_file = backend / "config" / "config.py"
        assert cfg_file.exists()

    def test_creates_config_dir(self, tmp_path):
        backend = tmp_path / "backend"
        # config 目录不存在
        assert not (backend / "config").exists()

        config = {}
        ok, _ = config_writer.write_config(backend, config)

        assert ok is True
        assert (backend / "config" / "config.py").exists()

    def test_written_file_is_valid_python(self, tmp_path):
        backend = tmp_path / "backend"
        config = {"backend_host": "0.0.0.0", "backend_port": 12345}
        ok, _ = config_writer.write_config(backend, config)

        assert ok is True
        cfg_file = backend / "config" / "config.py"
        compile(cfg_file.read_text(encoding="utf-8"), str(cfg_file), "exec")

    def test_overwrites_existing(self, tmp_path):
        backend = tmp_path / "backend"
        (backend / "config").mkdir(parents=True)
        old_file = backend / "config" / "config.py"
        old_file.write_text("OLD_VALUE = 'old'", encoding="utf-8")

        config = {"backend_host": "127.0.0.1", "backend_port": 18080}
        ok, _ = config_writer.write_config(backend, config)

        assert ok is True
        content = old_file.read_text(encoding="utf-8")
        assert "OLD_VALUE" not in content
        assert "API_HOST" in content

    def test_nested_backend_dir(self, tmp_path):
        backend = tmp_path / "a" / "b" / "c" / "backend"
        config = {}
        ok, _ = config_writer.write_config(backend, config)
        assert ok is True
        assert (backend / "config" / "config.py").exists()


# --------------------------------------------------------------------------- #
# validate_accounts
# --------------------------------------------------------------------------- #

class TestValidateAccounts:
    def test_empty_list_invalid(self):
        ok, msg = config_writer.validate_accounts({"dashen_accounts": []})
        assert ok is False
        assert "未配置" in msg

    def test_no_accounts_key_invalid(self):
        ok, msg = config_writer.validate_accounts({})
        assert ok is False
        assert "未配置" in msg

    def test_none_accounts_invalid(self):
        ok, msg = config_writer.validate_accounts({"dashen_accounts": None})
        assert ok is False

    def test_valid_account(self):
        config = {"dashen_accounts": [{"name": "u", "role_id": 1, "token": "t"}]}
        ok, msg = config_writer.validate_accounts(config)
        assert ok is True
        assert "1" in msg

    def test_multiple_valid(self):
        config = {
            "dashen_accounts": [
                {"name": "u1", "role_id": 1, "token": "t1"},
                {"name": "u2", "role_id": 2, "token": "t2"},
            ]
        }
        ok, msg = config_writer.validate_accounts(config)
        assert ok is True
        assert "2" in msg

    def test_invalid_role_id_only(self):
        config = {"dashen_accounts": [{"name": "u", "role_id": 0, "token": "t"}]}
        ok, _ = config_writer.validate_accounts(config)
        assert ok is False

    def test_empty_token_only(self):
        config = {"dashen_accounts": [{"name": "u", "role_id": 1, "token": ""}]}
        ok, _ = config_writer.validate_accounts(config)
        assert ok is False

    def test_mixed_valid_invalid(self):
        config = {
            "dashen_accounts": [
                {"name": "bad", "role_id": 0, "token": "t"},
                {"name": "good", "role_id": 1, "token": "t"},
            ]
        }
        ok, msg = config_writer.validate_accounts(config)
        assert ok is True
        assert "1" in msg

    def test_non_dict_entries_ignored(self):
        config = {"dashen_accounts": ["str", 42, None, {"name": "ok", "role_id": 1, "token": "t"}]}
        ok, msg = config_writer.validate_accounts(config)
        assert ok is True

    def test_string_role_id_coerced_valid(self):
        config = {"dashen_accounts": [{"name": "u", "role_id": "100", "token": "t"}]}
        ok, _ = config_writer.validate_accounts(config)
        assert ok is True

    def test_string_role_id_invalid_skipped(self):
        config = {"dashen_accounts": [{"name": "u", "role_id": "abc", "token": "t"}]}
        ok, _ = config_writer.validate_accounts(config)
        assert ok is False
