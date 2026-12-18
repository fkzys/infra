"""Tests for lib/ — pure logic + mocked externals."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# lib/jinja.py

class TestJinja:
    def test_renders_variables(self, tmp_path):
        (tmp_path / "t.j2").write_text("server={{ host }}:{{ port }}")
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        assert env.get_template("t.j2").render(host="1.2.3.4", port=8080) == "server=1.2.3.4:8080"

    def test_trim_blocks(self, tmp_path):
        (tmp_path / "t.j2").write_text("{% if true %}\nyes\n{% endif %}\n")
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        assert env.get_template("t.j2").render() == "yes\n"

    def test_lstrip_blocks(self, tmp_path):
        (tmp_path / "t.j2").write_text("  {% if true %}\nindented\n  {% endif %}\n")
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        assert env.get_template("t.j2").render() == "indented\n"

    def test_keep_trailing_newline(self, tmp_path):
        (tmp_path / "t.j2").write_text("content\n")
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        assert env.get_template("t.j2").render().endswith("\n")

    def test_missing_template_raises(self, tmp_path):
        from jinja2 import TemplateNotFound
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        with pytest.raises(TemplateNotFound):
            env.get_template("nonexistent.j2")

    def test_loop(self, tmp_path):
        (tmp_path / "t.j2").write_text("{% for p in ports %}{{ p }}\n{% endfor %}")
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        assert env.get_template("t.j2").render(ports=[80, 443]) == "80\n443\n"

    def test_nested_dict(self, tmp_path):
        (tmp_path / "t.j2").write_text("{{ db.host }}:{{ db.port }}")
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        result = env.get_template("t.j2").render(db={"host": "localhost", "port": 5432})
        assert result == "localhost:5432"

    def test_shared_templates_are_importable(self, tmp_path):
        (tmp_path / "t.j2").write_text(
            "{% from 'traefik.j2' import service with context %}"
            "{{ service({'service': 'x', 'port': 80}) }}"
        )
        from lib.jinja import create_jinja_env
        env = create_jinja_env(tmp_path)
        result = env.get_template("t.j2").render(map_host_loopback="1.2.3.4")
        assert "x:" in result
        assert "http://1.2.3.4:80" in result

# lib/sops.py

class TestSops:
    @patch("subprocess.run")
    def test_decrypt_success(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="key: value\nlist:\n  - a\n  - b\n", returncode=0
        )
        from lib.sops import decrypt_sops
        result = decrypt_sops(Path("/fake/secrets.enc.yaml"))
        assert result == {"key": "value", "list": ["a", "b"]}
        mock_run.assert_called_once_with(
            ["sops", "-d", "/fake/secrets.enc.yaml"],
            capture_output=True, text=True, check=True,
        )

    @patch("subprocess.run")
    def test_decrypt_nested_yaml(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="db:\n  host: localhost\n  port: 5432\n", returncode=0
        )
        from lib.sops import decrypt_sops
        result = decrypt_sops(Path("/fake/s.yaml"))
        assert result["db"]["host"] == "localhost"
        assert result["db"]["port"] == 5432

    @patch(
        "subprocess.run",
        side_effect=subprocess.CalledProcessError(1, "sops", stderr="bad"),
    )
    def test_decrypt_failure_exits(self, mock_run):
        from lib.sops import decrypt_sops
        with pytest.raises(SystemExit):
            decrypt_sops(Path("/fake/secrets.enc.yaml"))

    @patch("subprocess.run", side_effect=FileNotFoundError)
    def test_sops_not_found_exits(self, mock_run):
        from lib.sops import decrypt_sops
        with pytest.raises(SystemExit):
            decrypt_sops(Path("/fake/secrets.enc.yaml"))

# lib/remote.py

class TestRemote:
    @pytest.fixture(autouse=True)
    def _control_dir(self, tmp_path, monkeypatch):
        import lib.remote as remote
        monkeypatch.setattr(remote, "_SOCK_DIR", tmp_path / "cm")

    @patch("subprocess.run")
    def test_ssh_run_success(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        from lib.remote import ssh_run
        ssh_run("user@host", "echo hi", port=2222)
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert args[0] == "ssh"
        assert args[1:3] == ["-p", "2222"]
        assert args[-2:] == ["user@host", "echo hi"]

    @patch("subprocess.run")
    def test_ssh_run_multiplexes(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        from lib.remote import ssh_run
        ssh_run("user@host", "ls")
        args = mock_run.call_args[0][0]
        assert "ControlMaster=auto" in args
        assert "ControlPersist=60s" in args
        control_path = next(a for a in args if a.startswith("ControlPath="))
        assert control_path.endswith("/%C")

    @patch("subprocess.run")
    def test_ssh_read_file_multiplexes(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import ssh_read_file
        ssh_read_file("user@host", "/etc/conf")
        assert "ControlMaster=auto" in mock_run.call_args[0][0]

    @patch("subprocess.run")
    def test_write_secret_remote_multiplexes(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        from lib.remote import write_secret_remote
        write_secret_remote("user@host", "secret_data", "/etc/key")
        assert "ControlMaster=auto" in mock_run.call_args[0][0]

    @patch("subprocess.run")
    def test_rsync_shares_control_socket(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import rsync_file
        rsync_file(Path("/tmp/f"), "user@host", "/etc/f", 2222)
        args = mock_run.call_args[0][0]
        assert "--protect-args" in args
        ssh_cmd = args[args.index("-e") + 1]
        assert ssh_cmd.startswith("ssh ")
        assert "-p 2222" in ssh_cmd
        assert "ControlMaster=auto" in ssh_cmd
        assert "ControlPath=" in ssh_cmd
        assert "ControlPersist=60s" in ssh_cmd

    def test_control_socket_dir_is_private(self, tmp_path, monkeypatch):
        import lib.remote as remote
        d = tmp_path / "cm"
        d.mkdir(mode=0o755)
        monkeypatch.setattr(remote, "_SOCK_DIR", d)
        remote._ssh_opts(22)
        assert (d.stat().st_mode & 0o077) == 0

    @patch("subprocess.run")
    def test_ssh_run_default_port(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        from lib.remote import ssh_run
        ssh_run("user@host", "ls")
        args = mock_run.call_args[0][0]
        assert args[2] == "22"

    @patch("subprocess.run")
    def test_ssh_run_failure_exits(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stderr="refused")
        from lib.remote import ssh_run
        with pytest.raises(SystemExit):
            ssh_run("user@host", "fail")

    @patch("subprocess.run")
    def test_ssh_read_file(self, mock_run):
        mock_run.return_value = MagicMock(stdout="file content\n", returncode=0)
        from lib.remote import ssh_read_file
        assert ssh_read_file("user@host", "/etc/conf", port=22) == "file content\n"
        assert mock_run.call_args[0][0][-1] == "cat -- /etc/conf 2>/dev/null || true"

    @patch("subprocess.run")
    def test_ssh_read_file_quotes_path(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import ssh_read_file
        ssh_read_file("user@host", "/etc/conf with spaces; rm -rf /")
        assert mock_run.call_args[0][0][-1] == (
            "cat -- '/etc/conf with spaces; rm -rf /' 2>/dev/null || true"
        )

    @patch("subprocess.run")
    def test_ssh_read_stat(self, mock_run):
        mock_run.return_value = MagicMock(stdout="root root 0 0 644\n", returncode=0)
        from lib.remote import ssh_read_stat
        assert ssh_read_stat("user@host", "/etc/conf") == ("root", "root", "0", "0", "644")

    @patch("subprocess.run")
    def test_ssh_read_stat_quotes_path(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import ssh_read_stat
        ssh_read_stat("user@host", "/etc/conf with spaces")
        assert mock_run.call_args[0][0][-1] == (
            "stat -c '%U %G %u %g %a' -- '/etc/conf with spaces' 2>/dev/null || true"
        )

    @patch("subprocess.run")
    def test_ssh_read_stat_missing_returns_none(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import ssh_read_stat
        assert ssh_read_stat("user@host", "/nonexistent") is None

    @patch("subprocess.run")
    def test_ssh_read_stat_failure_raises(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="", returncode=255,
            stderr="ssh: connect to host s.example.com port 22: Connection refused",
        )
        from lib.remote import ssh_read_stat, RemoteError
        with pytest.raises(RemoteError, match="Connection refused"):
            ssh_read_stat("user@host", "/etc/conf")

    @patch("subprocess.run")
    def test_ssh_read_file_missing_returns_empty(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import ssh_read_file
        assert ssh_read_file("user@host", "/nonexistent") == ""

    @patch("subprocess.run")
    def test_ssh_read_file_failure_raises(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="", returncode=255,
            stderr="ssh: connect to host s.example.com port 22: Connection refused",
        )
        from lib.remote import ssh_read_file, RemoteError
        with pytest.raises(RemoteError, match="Connection refused"):
            ssh_read_file("user@host", "/etc/conf")

    @patch("subprocess.run")
    def test_ssh_readlink(self, mock_run):
        mock_run.return_value = MagicMock(stdout="/dev/null\n", returncode=0)
        from lib.remote import ssh_readlink
        assert ssh_readlink("user@host", "/etc/systemd/user/foo.service") == "/dev/null"
        assert "readlink" in mock_run.call_args[0][0][-1]

    @patch("subprocess.run")
    def test_ssh_readlink_missing_returns_empty(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import ssh_readlink
        assert ssh_readlink("user@host", "/nonexistent") == ""

    @patch("subprocess.run")
    def test_ssh_readlink_failure_raises(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout="", returncode=255,
            stderr="ssh: connect to host s.example.com port 22: Connection refused",
        )
        from lib.remote import ssh_readlink, RemoteError
        with pytest.raises(RemoteError, match="Connection refused"):
            ssh_readlink("user@host", "/etc/systemd/user/foo.service")

    @patch("subprocess.run")
    def test_rsync_checksum_changed(self, mock_run):
        mock_run.return_value = MagicMock(stdout="<fc.st...... file.conf\n", returncode=0)
        from lib.remote import rsync_file
        assert rsync_file(Path("/tmp/f"), "user@host", "/etc/f", 22) is True

    @patch("subprocess.run")
    def test_rsync_size_changed(self, mock_run):
        mock_run.return_value = MagicMock(stdout="<f..s....... file.conf\n", returncode=0)
        from lib.remote import rsync_file
        assert rsync_file(Path("/tmp/f"), "user@host", "/etc/f", 22) is True

    @patch("subprocess.run")
    def test_rsync_unchanged(self, mock_run):
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        from lib.remote import rsync_file
        assert rsync_file(Path("/tmp/f"), "user@host", "/etc/f", 22) is False

    @patch("subprocess.run")
    def test_rsync_dots_only_unchanged(self, mock_run):
        # rsync emits dots-only flags for timestamp-only diffs — not a real change
        mock_run.return_value = MagicMock(stdout=".f..t...... file.conf\n", returncode=0)
        from lib.remote import rsync_file
        assert rsync_file(Path("/tmp/f"), "user@host", "/etc/f", 22) is False

    @patch("subprocess.run")
    def test_rsync_new_file_on_remote(self, mock_run):
        # rsync emits '+' when file doesn't exist on remote yet
        mock_run.return_value = MagicMock(stdout="<f+++++++++ file.conf\n", returncode=0)
        from lib.remote import rsync_file
        assert rsync_file(Path("/tmp/f"), "user@host", "/etc/f", 22) is True

    @patch("subprocess.run")
    def test_rsync_failure_exits(self, mock_run):
        # rsync failed (e.g. parent directory missing on remote)
        mock_run.return_value = MagicMock(
            stdout="", returncode=23,
            stderr="rsync: mkdir \"/etc/systemd/system/i2pd.service.d\" failed: No such file or directory",
        )
        from lib.remote import rsync_file
        with pytest.raises(SystemExit):
            rsync_file(Path("/tmp/f"), "user@host", "/etc/systemd/system/i2pd.service.d/override.conf", 22)

    @patch("subprocess.run")
    def test_write_secret_remote(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        from lib.remote import write_secret_remote
        write_secret_remote("user@host", "secret_data", "/etc/key", 22)
        call_kw = mock_run.call_args
        assert call_kw.kwargs["input"] == "secret_data"
        assert call_kw.kwargs["check"] is True
        assert call_kw.args[0][-1] == "cat > /etc/key && chmod 600 /etc/key"

    @patch("subprocess.run")
    def test_write_secret_remote_quotes_path(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        from lib.remote import write_secret_remote
        write_secret_remote("user@host", "secret_data", "/etc/key with space")
        assert mock_run.call_args.args[0][-1] == (
            "cat > '/etc/key with space' && chmod 600 '/etc/key with space'"
        )

# lib/cloudflare.py

class TestCloudflare:
    def test_create_uploader_valid(self):
        from lib.cloudflare import create_uploader
        secrets = {
            "cloudflare": {
                "account_id": "acc", "api_token": "tok",
                "kv_namespace_id": "ns", "worker_domain": "w.example.com",
            }
        }
        u = create_uploader(secrets)
        assert u is not None
        assert u.worker_domain == "w.example.com"

    def test_create_uploader_strips_trailing_slash(self):
        from lib.cloudflare import create_uploader
        secrets = {
            "cloudflare": {
                "account_id": "a", "api_token": "t",
                "kv_namespace_id": "n", "worker_domain": "w.example.com/",
            }
        }
        assert not create_uploader(secrets).worker_domain.endswith("/")

    @pytest.mark.parametrize("cf", [
        {"account_id": "acc"},
        {"account_id": "a", "api_token": "t"},
        {},
    ])
    def test_create_uploader_missing_fields(self, cf):
        from lib.cloudflare import create_uploader
        assert create_uploader({"cloudflare": cf}) is None

    def test_create_uploader_no_cloudflare_key(self):
        from lib.cloudflare import create_uploader
        assert create_uploader({}) is None

    @patch("requests.put")
    def test_upload_returns_url(self, mock_put):
        mock_put.return_value = MagicMock(ok=True)
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        assert kv.upload("key1", "content") == "https://w.example.com/key1"

    @patch("requests.put")
    def test_upload_sends_utf8(self, mock_put):
        mock_put.return_value = MagicMock(ok=True)
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        kv.upload("k", "данные")
        call_kw = mock_put.call_args
        assert call_kw.kwargs["data"] == "данные".encode("utf-8")

    @patch("requests.put")
    def test_upload_failure_raises(self, mock_put):
        resp = MagicMock(ok=False, status_code=403, text="forbidden")
        resp.raise_for_status.side_effect = Exception("403")
        mock_put.return_value = resp
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        with pytest.raises(Exception):
            kv.upload("key1", "content")

    @patch("requests.delete")
    def test_delete(self, mock_del):
        mock_del.return_value = MagicMock()
        mock_del.return_value.raise_for_status = MagicMock()
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        kv.delete("key1")
        assert "/values/key1" in mock_del.call_args[0][0]

    @patch("requests.get")
    def test_list_keys_single_page(self, mock_get):
        mock_get.return_value = MagicMock()
        mock_get.return_value.raise_for_status = MagicMock()
        mock_get.return_value.json.return_value = {
            "result": [{"name": "k1"}, {"name": "k2"}],
            "result_info": {"cursor": ""},
        }
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        keys, cursor = kv.list_keys()
        assert len(keys) == 2
        assert cursor == ""

    @patch("requests.get")
    def test_list_keys_with_prefix(self, mock_get):
        mock_get.return_value = MagicMock()
        mock_get.return_value.raise_for_status = MagicMock()
        mock_get.return_value.json.return_value = {
            "result": [], "result_info": {"cursor": ""},
        }
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        kv.list_keys(prefix="phone-")
        assert mock_get.call_args.kwargs["params"]["prefix"] == "phone-"

    @patch("requests.get")
    def test_list_all_keys_pagination(self, mock_get):
        page1 = MagicMock()
        page1.raise_for_status = MagicMock()
        page1.json.return_value = {
            "result": [{"name": "k1"}], "result_info": {"cursor": "cur1"},
        }
        page2 = MagicMock()
        page2.raise_for_status = MagicMock()
        page2.json.return_value = {
            "result": [{"name": "k2"}], "result_info": {"cursor": ""},
        }
        mock_get.side_effect = [page1, page2]
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        assert len(kv.list_all_keys()) == 2
        assert mock_get.call_count == 2

    @patch("requests.delete")
    @patch("requests.get")
    def test_delete_by_prefix(self, mock_get, mock_del):
        mock_get.return_value = MagicMock()
        mock_get.return_value.raise_for_status = MagicMock()
        mock_get.return_value.json.return_value = {
            "result": [{"name": "pfx/a"}, {"name": "pfx/b"}],
            "result_info": {"cursor": ""},
        }
        mock_del.return_value = MagicMock()
        mock_del.return_value.raise_for_status = MagicMock()
        from lib.cloudflare import CFKVUploader
        kv = CFKVUploader("acc", "tok", "ns", "w.example.com")
        deleted = kv.delete_by_prefix("pfx/")
        assert deleted == ["pfx/a", "pfx/b"]
        assert mock_del.call_count == 2

# lib/gcore.py

class TestGcore:
    def test_create_uploader_valid(self):
        from lib.gcore import create_uploader
        secrets = {
            "gcore": {
                "api_token": "tok", "store_id": 130,
                "app_url": "https://app.example.com",
            }
        }
        u = create_uploader(secrets)
        assert u is not None
        assert u.store_id == 130
        assert u.app_url == "https://app.example.com"

    def test_create_uploader_strips_trailing_slash(self):
        from lib.gcore import create_uploader
        secrets = {
            "gcore": {
                "api_token": "t", "store_id": 1,
                "app_url": "https://app.example.com/",
            }
        }
        assert not create_uploader(secrets).app_url.endswith("/")

    @pytest.mark.parametrize("gc", [
        {"api_token": "tok"},
        {"api_token": "tok", "store_id": 1},
        {"store_id": 1, "app_url": "https://app.example.com"},
        {},
    ])
    def test_create_uploader_missing_fields(self, gc):
        from lib.gcore import create_uploader
        assert create_uploader({"gcore": gc}) is None

    def test_create_uploader_no_gcore_key(self):
        from lib.gcore import create_uploader
        assert create_uploader({}) is None

    @patch("requests.put")
    def test_upload_returns_url(self, mock_put):
        mock_put.return_value = MagicMock(ok=True)
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        assert kv.upload("key1", "content") == "https://app.example.com/key1"

    @patch("requests.put")
    def test_upload_sends_add_op(self, mock_put):
        mock_put.return_value = MagicMock(ok=True)
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        kv.upload("phone/config.json", "данные")
        call_kw = mock_put.call_args
        assert call_kw.args[0].endswith("/kv/130/data")
        assert call_kw.kwargs["headers"]["Authorization"] == "APIKey tok"
        assert call_kw.kwargs["json"] == [{
            "op": "add",
            "key": "phone/config.json",
            "datatype": "kv",
            "payload": {"encoding": "plain", "value": "данные"},
        }]

    @patch("requests.put")
    def test_upload_failure_raises(self, mock_put):
        resp = MagicMock(ok=False, status_code=403, text="forbidden")
        resp.raise_for_status.side_effect = Exception("403")
        mock_put.return_value = resp
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        with pytest.raises(Exception):
            kv.upload("key1", "content")

    @patch("requests.put")
    def test_delete(self, mock_put):
        mock_put.return_value = MagicMock()
        mock_put.return_value.raise_for_status = MagicMock()
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        kv.delete("key1")
        assert mock_put.call_args.kwargs["json"] == [
            {"op": "del_key", "key": "key1", "datatype": "kv"}
        ]

    @patch("requests.get")
    def test_list_all_keys_single_page(self, mock_get):
        mock_get.return_value = MagicMock()
        mock_get.return_value.raise_for_status = MagicMock()
        mock_get.return_value.json.return_value = {
            "count": 2,
            "entries": [{"key": "k1"}, {"key": "k2"}],
        }
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        assert kv.list_all_keys() == [{"name": "k1"}, {"name": "k2"}]

    @patch("requests.get")
    def test_list_all_keys_prefix_filter(self, mock_get):
        mock_get.return_value = MagicMock()
        mock_get.return_value.raise_for_status = MagicMock()
        mock_get.return_value.json.return_value = {
            "count": 2,
            "entries": [{"key": "pfx/a"}, {"key": "other/b"}],
        }
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        assert kv.list_all_keys(prefix="pfx/") == [{"name": "pfx/a"}]

    @patch("requests.get")
    def test_list_all_keys_pagination(self, mock_get):
        page1 = MagicMock()
        page1.raise_for_status = MagicMock()
        page1.json.return_value = {
            "count": 2, "entries": [{"key": "k1"}],
        }
        page2 = MagicMock()
        page2.raise_for_status = MagicMock()
        page2.json.return_value = {
            "count": 2, "entries": [{"key": "k2"}],
        }
        mock_get.side_effect = [page1, page2]
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        assert kv.list_all_keys() == [{"name": "k1"}, {"name": "k2"}]
        assert mock_get.call_count == 2

    @patch("requests.put")
    @patch("requests.get")
    def test_delete_by_prefix(self, mock_get, mock_put):
        mock_get.return_value = MagicMock()
        mock_get.return_value.raise_for_status = MagicMock()
        mock_get.return_value.json.return_value = {
            "count": 2,
            "entries": [{"key": "pfx/a"}, {"key": "pfx/b"}],
        }
        mock_put.return_value = MagicMock()
        mock_put.return_value.raise_for_status = MagicMock()
        from lib.gcore import GcoreKVUploader
        kv = GcoreKVUploader("tok", 130, "https://app.example.com")
        deleted = kv.delete_by_prefix("pfx/")
        assert deleted == ["pfx/a", "pfx/b"]
        ops = mock_put.call_args.kwargs["json"]
        assert [op["key"] for op in ops] == ["pfx/a", "pfx/b"]
        assert all(op["op"] == "del_key" for op in ops)

# lib/deploy.py

class TestDeployHelpers:
    def test_resolve_target(self):
        from lib.deploy import resolve_target
        hosts = {
            "srv1": {"address": "s1.example.com", "ssh_port": 2222, "ssh_user": "admin"},
        }
        target, port = resolve_target(hosts, "srv1")
        assert target == "admin@s1.example.com"
        assert port == 2222

    def test_resolve_target_defaults(self):
        from lib.deploy import resolve_target
        target, port = resolve_target({"srv": {"address": "srv.example.com"}}, "srv")
        assert target == "root@srv.example.com"
        assert port == 22

    def test_resolve_target_missing_exits(self):
        from lib.deploy import resolve_target
        with pytest.raises(SystemExit):
            resolve_target({"srv": {}}, "nonexistent")

    @pytest.mark.parametrize("opts,expected", [
        ({"owner": "root:root", "mode": "600"}, " (root:root, 600)"),
        ({"owner": "33:33"}, " (33:33)"),
        ({"mode": "755"}, " (755)"),
        ({}, ""),
        (None, ""),
    ])
    def test_fmt_opts(self, opts, expected):
        from lib.deploy import _fmt_opts
        assert _fmt_opts(opts) == expected

    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    def test_apply_opts_quotes_path(self, mock_stat, mock_ssh):
        from lib.deploy import _apply_opts
        changed = _apply_opts(
            {"owner": "root:root", "mode": "0644"},
            "/tmp/a b;x",
            "root@host",
            22,
        )
        assert changed is True
        mock_ssh.assert_called_once_with(
            "root@host",
            "chown root:root '/tmp/a b;x' && chmod 0644 '/tmp/a b;x'",
            22,
        )

    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.ssh_read_stat", return_value=("root", "root", "0", "0", "644"))
    def test_apply_opts_skips_matching_remote_opts(self, mock_stat, mock_ssh):
        from lib.deploy import _apply_opts
        changed = _apply_opts(
            {"owner": "root:root", "mode": "0644"},
            "/etc/conf",
            "root@host",
            22,
        )
        assert changed is False
        mock_ssh.assert_not_called()

    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.ssh_read_stat", return_value=("root", "root", "0", "0", "600"))
    def test_apply_opts_changes_only_mismatched_field(self, mock_stat, mock_ssh):
        from lib.deploy import _apply_opts
        changed = _apply_opts(
            {"owner": "root:root", "mode": "0644"},
            "/etc/conf",
            "root@host",
            22,
        )
        assert changed is True
        mock_ssh.assert_called_once_with("root@host", "chmod 0644 /etc/conf", 22)


class TestServiceDeployer:
    def _make_deployer(self, tmp_path, **overrides):
        from lib.deploy import ServiceDeployer
        config = {
            "templates_dir": tmp_path,
            "secrets_file": Path("/tmp/s"),
            "files": [],
            **overrides,
        }
        return ServiceDeployer(config)

    # _parse_file_entry()

    def test_parse_two_element_entry(self, tmp_path):
        d = self._make_deployer(tmp_path)
        tpl, rp, opts = d._parse_file_entry(("c.yml.j2", "/opt/c.yml"), {})
        assert tpl == "c.yml.j2"
        assert rp == "/opt/c.yml"
        assert opts == {"owner": "root:root", "mode": "0644"}

    def test_parse_file_entry_merges_defaults(self, tmp_path):
        d = self._make_deployer(tmp_path)
        _, _, opts = d._parse_file_entry(
            ("c.yml.j2", "/opt/c.yml", {"mode": "0600"}), {}
        )
        assert opts == {"owner": "root:root", "mode": "0600"}

    def test_parse_file_entry_rootless_keeps_opts(self, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path, rootless=RootlessLayout.for_service("svc")
        )
        _, _, opts = d._parse_file_entry(("c.yml.j2", "/opt/c.yml"), {})
        assert opts == {}

    def test_parse_file_entry_rootless_keeps_partial_opts(self, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path, rootless=RootlessLayout.for_service("svc")
        )
        _, _, opts = d._parse_file_entry(
            ("c.yml.j2", "/opt/c.yml", {"mode": "0600"}), {}
        )
        assert opts == {"mode": "0600"}

    def test_parse_three_element_entry(self, tmp_path):
        d = self._make_deployer(tmp_path)
        _, _, opts = d._parse_file_entry(
            ("wg.j2", "/etc/wg0.conf", {"owner": "root:root", "mode": "600"}), {}
        )
        assert opts == {"owner": "root:root", "mode": "600"}

    def test_parse_callable_path(self, tmp_path):
        d = self._make_deployer(tmp_path)
        _, rp, _ = d._parse_file_entry(
            ("t.j2", lambda s: f"/opt/{s['name']}/conf"), {"name": "myapp"}
        )
        assert rp == "/opt/myapp/conf"

    def test_parse_symlink_entry_link_then_target(self, tmp_path):
        d = self._make_deployer(tmp_path)
        assert d._parse_symlink_entry(
            ("/etc/systemd/user/foo.service", "/dev/null"), {}
        ) == ("/etc/systemd/user/foo.service", "/dev/null")

    def test_parse_symlink_entry_callables(self, tmp_path):
        d = self._make_deployer(tmp_path)
        link, link_target = d._parse_symlink_entry(
            (lambda s: f"/etc/{s['name']}", lambda s: "/dev/null"),
            {"name": "foo"},
        )
        assert link == "/etc/foo"
        assert link_target == "/dev/null"

    def test_iter_symlinks_callable(self, tmp_path):
        d = self._make_deployer(
            tmp_path,
            symlinks=lambda secrets, instance_name: [
                (f"/etc/{instance_name}.service", "/dev/null")
            ],
        )
        assert d._iter_symlinks({}, "foo") == [("/etc/foo.service", "/dev/null")]

    # _parse_dir_entry() / _flatten_dirs()

    def test_parse_dir_entry_defaults(self, tmp_path):
        d = self._make_deployer(tmp_path)
        assert d._parse_dir_entry("/opt/a", {}) == (
            "/opt/a", {"owner": "root:root", "mode": "0755"}
        )

    def test_parse_dir_entry_tuple(self, tmp_path):
        d = self._make_deployer(tmp_path)
        assert d._parse_dir_entry(("/opt/a", {"mode": "0700"}), {}) == (
            "/opt/a", {"owner": "root:root", "mode": "0700"}
        )

    def test_parse_dir_entry_callable(self, tmp_path):
        d = self._make_deployer(tmp_path)
        path, opts = d._parse_dir_entry(
            (lambda s, i: f"/opt/{i}", {"mode": "0700"}), {}, "i1"
        )
        assert path == "/opt/i1"
        assert opts == {"owner": "root:root", "mode": "0700"}

    def test_parse_dir_entry_rootless_keeps_opts(self, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path, rootless=RootlessLayout.for_service("svc")
        )
        assert d._parse_dir_entry("/opt/a", {}) == ("/opt/a", {})

    def test_parse_dir_entry_rootless_keeps_partial_opts(self, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path, rootless=RootlessLayout.for_service("svc")
        )
        assert d._parse_dir_entry(
            ("/opt/a", {"owner": "svc:svc"}), {}
        ) == ("/opt/a", {"owner": "svc:svc"})

    @pytest.mark.parametrize("opts", [
        {"mode": 0},
        {"mode": ""},
        {"mode": "8"},
        {"mode": "0999"},
        {"mode": "00000"},
        {"owner": ""},
        {"owner": "root:root; rm -rf /"},
        {"owner": "root:root "},
    ])
    def test_parse_rejects_invalid_opts(self, tmp_path, opts):
        d = self._make_deployer(tmp_path)
        with pytest.raises(ValueError, match="invalid"):
            d._parse_file_entry(("c.j2", "/etc/c", opts), {})

    def test_parse_rootless_rejects_invalid_opts(self, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path, rootless=RootlessLayout.for_service("svc")
        )
        with pytest.raises(ValueError, match="invalid mode"):
            d._parse_file_entry(("c.j2", "/etc/c", {"mode": "bad"}), {})

    def test_flatten_dirs_nested(self, tmp_path):
        d = self._make_deployer(tmp_path)
        items = d._flatten_dirs(
            ["/opt/a", [("/opt/b", {"mode": "0700"})]], {}
        )
        assert items == [
            ("/opt/a", {"owner": "root:root", "mode": "0755"}),
            ("/opt/b", {"owner": "root:root", "mode": "0700"}),
        ]

    # images and daemon-reload

    def test_extract_images(self, tmp_path):
        d = self._make_deployer(tmp_path)
        rendered = (
            "[Unit]\n"
            "Image=ignored.example/x:1\n"
            "[Container]\n"
            "Image=docker.io/a:1\n"
            "Image='docker.io/b:2'\n"
            "Image = docker.io/c:3\n"
            "Image=local.image\n"
            "Image=docker.io/%i\n"
            "Environment=NOT_IMAGE=x\n"
            "Image=docker.io/a:1\n"
        )
        assert d._extract_images(rendered) == [
            "docker.io/a:1", "docker.io/b:2", "docker.io/c:3"
        ]

    @patch("lib.deploy.ssh_run")
    def test_pull_uses_service_user_for_rootless_units(self, mock_ssh, tmp_path):
        from lib.jinja import create_jinja_env
        from lib.rootless import RootlessLayout
        layout = RootlessLayout.for_service("svc")
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=docker.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            rootless=layout,
            files=[("a.container.j2", layout.quadlet("a.container"))],
        )
        d.pull({"srv1": {"address": "s.example.com"}}, {"host": "srv1"},
               create_jinja_env(tmp_path))
        cmd = mock_ssh.call_args[0][1]
        assert "runuser -u svc" in cmd
        assert "podman pull docker.io/a:1" in cmd

    @patch("lib.deploy.ssh_run")
    def test_pull_uses_root_for_units_outside_home(self, mock_ssh, tmp_path):
        from lib.jinja import create_jinja_env
        from lib.rootless import RootlessLayout
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=quay.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            rootless=RootlessLayout.for_service("svc"),
            files=[("a.container.j2", "/etc/containers/systemd/a.container")],
        )
        d.pull({"srv1": {"address": "s.example.com"}}, {"host": "srv1"},
               create_jinja_env(tmp_path))
        assert mock_ssh.call_args[0][1] == "podman pull quay.io/a:1"

    @patch("lib.deploy.ssh_run")
    def test_pull_without_container_units_does_not_connect(self, mock_ssh, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        d = self._make_deployer(tmp_path, files=[("a.j2", "/etc/a.conf")])
        d.pull({"srv1": {"address": "s.example.com"}}, {"host": "srv1"},
               create_jinja_env(tmp_path))
        mock_ssh.assert_not_called()
        assert "no container images" in capsys.readouterr().out

    @patch("lib.deploy.ssh_run")
    def test_reload_rootless_only(self, mock_ssh, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path,
            rootless=RootlessLayout.for_service("svc"),
            files=[],
        )
        d.reload({"srv1": {"address": "s.example.com"}}, {"host": "srv1"})
        assert mock_ssh.call_count == 1
        assert "systemctl --user daemon-reload" in mock_ssh.call_args[0][1]

    @patch("lib.deploy.ssh_run")
    def test_reload_rootful_without_layout(self, mock_ssh, tmp_path):
        d = self._make_deployer(tmp_path, files=[])
        d.reload({"srv1": {"address": "s.example.com"}}, {"host": "srv1"})
        assert mock_ssh.call_args[0][1] == "systemctl daemon-reload"

    @patch("lib.deploy.ssh_run")
    def test_reload_rootless_ignores_non_unit_outside_home(self, mock_ssh, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path,
            rootless=RootlessLayout.for_service("svc"),
            files=[("t.j2", "/etc/traefik/dynamic/t.yml")],
        )
        d.reload({"srv1": {"address": "s.example.com"}}, {"host": "srv1"})
        assert mock_ssh.call_count == 1
        assert "systemctl --user daemon-reload" in mock_ssh.call_args[0][1]

    @patch("lib.deploy.ssh_run")
    def test_reload_both_scopes_for_mixed_service(self, mock_ssh, tmp_path):
        from lib.rootless import RootlessLayout
        d = self._make_deployer(
            tmp_path,
            rootless=RootlessLayout.for_service("svc"),
            files=[("a.j2", "/etc/containers/systemd/a.container")],
        )
        d.reload({"srv1": {"address": "s.example.com"}}, {"host": "srv1"})
        cmds = [c[0][1] for c in mock_ssh.call_args_list]
        assert any("systemctl --user daemon-reload" in c for c in cmds)
        assert "systemctl daemon-reload" in cmds

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_pulls_and_reloads_before_restart(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        from lib.jinja import create_jinja_env
        from lib.rootless import RootlessLayout
        layout = RootlessLayout.for_service("svc")
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=docker.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            rootless=layout,
            files=[("a.container.j2", layout.quadlet("a.container"))],
            restart_cmd="systemctl --user restart svc.service",
        )
        d.deploy({"srv1": {"address": "s.example.com"}}, {"host": "srv1"},
                 create_jinja_env(tmp_path), pull=True, reload=True)
        cmds = [c[0][1] for c in mock_ssh.call_args_list]
        pull_idx = next(i for i, c in enumerate(cmds) if "podman pull" in c)
        reload_idx = next(i for i, c in enumerate(cmds) if "daemon-reload" in c)
        restart_idx = next(i for i, c in enumerate(cmds) if "restart" in c)
        assert pull_idx < restart_idx
        assert reload_idx < restart_idx

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run", side_effect=SystemExit(1))
    def test_deploy_stops_when_pull_fails(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        from lib.jinja import create_jinja_env
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=docker.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            files=[("a.container.j2", "/etc/containers/systemd/a.container")],
            restart_cmd="systemctl restart svc",
        )
        with pytest.raises(SystemExit):
            d.deploy({"srv1": {"address": "s.example.com"}}, {"host": "srv1"},
                     create_jinja_env(tmp_path), pull=True)
        assert not any("restart" in str(c) for c in mock_ssh.call_args_list)

    # _build_context()

    def test_context_single_instance(self, tmp_path):
        d = self._make_deployer(tmp_path)
        secrets = {"host": "srv1", "db_pass": "x"}
        assert d._build_context(secrets) is secrets

    def test_context_multi_instance(self, tmp_path):
        d = self._make_deployer(tmp_path, multi_instance=True)
        secrets = {
            "common": {"cert": "example.com"},
            "instances": {"i1": {"host": "srv1", "domain": "d1.example.com"}},
        }
        ctx = d._build_context(secrets, "i1")
        assert ctx["common"]["cert"] == "example.com"
        assert ctx["instance"]["domain"] == "d1.example.com"
        assert ctx["instance_name"] == "i1"

    def test_context_custom_instances_key(self, tmp_path):
        d = self._make_deployer(
            tmp_path, multi_instance=True, instances_key="relay_instances"
        )
        secrets = {
            "relay_instances": {"r1": {"host": "srv1", "domain": "r1.example.com"}},
        }
        ctx = d._build_context(secrets, "r1")
        assert ctx["instance"]["domain"] == "r1.example.com"
        assert ctx["instance_name"] == "r1"

    def test_context_multi_instance_missing_common(self, tmp_path):
        d = self._make_deployer(tmp_path, multi_instance=True)
        secrets = {"instances": {"i1": {"host": "srv1"}}}
        ctx = d._build_context(secrets, "i1")
        assert ctx["common"] == {}

    def test_context_custom_builder(self, tmp_path):
        d = self._make_deployer(
            tmp_path,
            context_builder=lambda s, i: {"custom": True, "inst": i},
        )
        assert d._build_context({}, "x") == {"custom": True, "inst": "x"}

    # _get_host_ref()

    def test_host_ref_single(self, tmp_path):
        d = self._make_deployer(tmp_path)
        assert d._get_host_ref({"host": "srv1"}) == "srv1"

    def test_host_ref_multi(self, tmp_path):
        d = self._make_deployer(tmp_path, multi_instance=True)
        secrets = {"instances": {"i1": {"host": "srv2"}}}
        assert d._get_host_ref(secrets, "i1") == "srv2"

    # render()

    def test_render_single(self, tmp_path, capsys):
        (tmp_path / "app.conf.j2").write_text("host={{ host }}\npass={{ db_pass }}\n")
        d = self._make_deployer(tmp_path, files=[("app.conf.j2", "/opt/app/conf")])
        from lib.jinja import create_jinja_env
        d.render({"host": "srv1", "db_pass": "p@ss"}, create_jinja_env(tmp_path))
        out = capsys.readouterr().out
        assert "host=srv1" in out
        assert "pass=p@ss" in out

    def test_render_multi(self, tmp_path, capsys):
        (tmp_path / "svc.j2").write_text("d={{ instance.domain }} c={{ common.cert }}\n")
        d = self._make_deployer(
            tmp_path,
            files=[("svc.j2", "/opt/svc/conf")],
            multi_instance=True,
        )
        from lib.jinja import create_jinja_env
        secrets = {
            "common": {"cert": "example.com"},
            "instances": {"i1": {"host": "srv1", "domain": "d1.example.com"}},
        }
        d.render(secrets, create_jinja_env(tmp_path), "i1")
        out = capsys.readouterr().out
        assert "d=d1.example.com" in out
        assert "c=example.com" in out

    def test_render_shows_opts(self, tmp_path, capsys):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/etc/conf", {"owner": "root:root", "mode": "600"})],
        )
        from lib.jinja import create_jinja_env
        d.render({"host": "srv1"}, create_jinja_env(tmp_path))
        out = capsys.readouterr().out
        assert "root:root" in out
        assert "600" in out

    def test_render_shows_symlinks(self, tmp_path, capsys):
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
        )
        from lib.jinja import create_jinja_env
        d.render({"host": "srv1"}, create_jinja_env(tmp_path))
        out = capsys.readouterr().out
        assert "/etc/systemd/user/foo.service -> /dev/null" in out

    # deploy()

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_restarts_on_change(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        (tmp_path / "t.j2").write_text("content\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            restart_cmd="systemctl restart svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        # restart_cmd was executed
        restart_calls = [c for c in mock_ssh.call_args_list if "restart" in str(c)]
        assert len(restart_calls) == 1

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_no_restart_when_unchanged(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        mock_opts.return_value = False
        (tmp_path / "t.j2").write_text("content\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            restart_cmd="systemctl restart svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        restart_calls = [c for c in mock_ssh.call_args_list if "restart" in str(c)]
        assert len(restart_calls) == 0
        assert "no changes" in capsys.readouterr().out

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_force_restart_when_unchanged(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        (tmp_path / "t.j2").write_text("content\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            restart_cmd="systemctl restart svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path), force_restart=True)
        restart_calls = [c for c in mock_ssh.call_args_list if "restart" in str(c)]
        assert len(restart_calls) == 1

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_unchanged_suggests_restart(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        mock_opts.return_value = False
        (tmp_path / "t.j2").write_text("content\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            restart_cmd="systemctl restart svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        assert "use --restart" in capsys.readouterr().out

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_no_restart_flag(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        (tmp_path / "t.j2").write_text("content\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            restart_cmd="systemctl restart svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path), no_restart=True)
        restart_calls = [c for c in mock_ssh.call_args_list if "restart" in str(c)]
        assert len(restart_calls) == 0

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_creates_setup_dirs(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            setup_dirs=["/opt/svc", "/opt/svc/data"],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        mkdir_calls = [c for c in mock_ssh.call_args_list if "mkdir" in str(c)]
        assert len(mkdir_calls) == 1
        assert mkdir_calls[0][0][1] == "mkdir -p /opt/svc /opt/svc/data"
        assert [c.args for c in mock_opts.call_args_list] == [
            ({"owner": "root:root", "mode": "0755"}, "/opt/svc", "root@s.example.com", 22),
            ({"owner": "root:root", "mode": "0755"}, "/opt/svc/data", "root@s.example.com", 22),
            ({"owner": "root:root", "mode": "0644"}, "/opt/conf", "root@s.example.com", 22),
        ]

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    @patch("lib.deploy.ssh_run")
    def test_deploy_setup_dirs_with_opts(self, mock_ssh, mock_stat, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            setup_dirs=[("/opt/podman/opencloud", {"owner": "1000:1000"}), ("/opt/podman/opencloud/config", {"owner": "1000:1000", "mode": "700"})],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        cmds = [c[0][1] for c in mock_ssh.call_args_list]
        assert cmds == [
            "mkdir -p /opt/podman/opencloud /opt/podman/opencloud/config",
            "chown 1000:1000 /opt/podman/opencloud && chmod 0755 /opt/podman/opencloud",
            "chown 1000:1000 /opt/podman/opencloud/config && chmod 700 /opt/podman/opencloud/config",
            "chown root:root /opt/conf && chmod 0644 /opt/conf",
        ]

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    @patch("lib.deploy.ssh_run")
    def test_deploy_applies_opts(self, mock_ssh, mock_stat, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/etc/wg0.conf", {"owner": "root:root", "mode": "600"})],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        cmds = [c[0][1] for c in mock_ssh.call_args_list]
        assert cmds == ["chown root:root /etc/wg0.conf && chmod 600 /etc/wg0.conf"]

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    @patch("lib.deploy.ssh_run")
    def test_deploy_applies_default_file_and_dir_opts(self, mock_ssh, mock_stat, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/etc/conf")],
            setup_dirs=["/etc/svc"],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        cmds = [c[0][1] for c in mock_ssh.call_args_list]
        assert "chown root:root /etc/conf && chmod 0644 /etc/conf" in cmds
        assert "chown root:root /etc/svc && chmod 0755 /etc/svc" in cmds

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy.ssh_read_stat", return_value=("root", "root", "0", "0", "600"))
    @patch("lib.deploy.ssh_run")
    def test_deploy_permission_change_triggers_restart(self, mock_ssh, mock_stat, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/etc/conf")],
            restart_cmd="systemctl restart svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        cmds = [c[0][1] for c in mock_ssh.call_args_list]
        assert "chmod 0644 /etc/conf" in cmds
        assert "systemctl restart svc" in cmds

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_reports_unreachable_stat(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        from lib.remote import RemoteError
        mock_opts.side_effect = RemoteError("refused")
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path, files=[("t.j2", "/opt/conf")])
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        with pytest.raises(SystemExit) as exc:
            d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        assert exc.value.code == 1
        assert "unreachable\033[0m: refused" in capsys.readouterr().err

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts", return_value=False)
    @patch("lib.deploy.ssh_run")
    def test_deploy_setup_dirs_quotes_paths(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        d = self._make_deployer(
            tmp_path,
            files=[],
            setup_dirs=["/opt/a b", "/opt/c;d"],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        assert mock_ssh.call_args_list[0][0][1] == "mkdir -p '/opt/a b' '/opt/c;d'"

    @patch("lib.deploy.ssh_readlink", return_value="")
    @patch("lib.deploy.ssh_run")
    def test_deploy_creates_symlink(self, mock_ssh, mock_readlink, tmp_path):
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        link_calls = [str(c) for c in mock_ssh.call_args_list if "ln -sfn" in str(c)]
        assert len(link_calls) == 1
        assert "/dev/null" in link_calls[0]
        assert "/etc/systemd/user/foo.service" in link_calls[0]

    @patch("lib.deploy.ssh_readlink", return_value="/dev/null")
    @patch("lib.deploy.ssh_run")
    def test_deploy_keeps_matching_symlink(self, mock_ssh, mock_readlink, tmp_path):
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        assert not any("ln -sfn" in str(c) for c in mock_ssh.call_args_list)

    @patch("lib.deploy.ssh_readlink", return_value="")
    @patch("lib.deploy.ssh_run")
    def test_deploy_symlink_change_triggers_restart(self, mock_ssh, mock_readlink, tmp_path):
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
            restart_cmd="systemctl daemon-reload",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        assert any("daemon-reload" in str(c) for c in mock_ssh.call_args_list)

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_calls_secrets_hooks(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        hook = MagicMock()
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            secrets_hooks=[hook],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        hook.assert_called_once()
        # hook receives (secrets, target, port)
        assert hook.call_args[0][0] is secrets

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_callable_restart_cmd(self, mock_ssh, mock_opts, mock_rsync, tmp_path, capsys):
        (tmp_path / "t.j2").write_text("content\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            multi_instance=True,
            restart_cmd=lambda secrets, instance_name: f"systemctl restart {secrets['instances'][instance_name]['service']}",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {
            "instances": {"i1": {"host": "srv1", "service": "app"}},
        }
        d.deploy(hosts, secrets, create_jinja_env(tmp_path), instance_name="i1")
        restart_calls = [c for c in mock_ssh.call_args_list if "restart app" in str(c)]
        assert len(restart_calls) == 1

    # run_cli() --pull / --reload

    @patch("lib.deploy.rsync_file")
    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.load_hosts")
    @patch("lib.deploy.decrypt_sops")
    def test_cli_pull_alone_skips_file_sync(self, mock_sops, mock_hosts, mock_ssh,
                                            mock_rsync, tmp_path, monkeypatch):
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=docker.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            files=[("a.container.j2", "/etc/containers/systemd/a.container")],
        )
        mock_sops.return_value = {"host": "srv1"}
        mock_hosts.return_value = {"srv1": {"address": "s.example.com"}}
        monkeypatch.setattr(sys, "argv", ["deploy.py", "--pull"])
        d.run_cli()
        mock_rsync.assert_not_called()
        assert any("podman pull docker.io/a:1" in str(c)
                   for c in mock_ssh.call_args_list)

    @patch("lib.deploy.rsync_file")
    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.load_hosts")
    @patch("lib.deploy.decrypt_sops")
    def test_cli_reload_alone_skips_file_sync(self, mock_sops, mock_hosts, mock_ssh,
                                              mock_rsync, tmp_path, monkeypatch):
        d = self._make_deployer(tmp_path, files=[])
        mock_sops.return_value = {"host": "srv1"}
        mock_hosts.return_value = {"srv1": {"address": "s.example.com"}}
        monkeypatch.setattr(sys, "argv", ["deploy.py", "--reload"])
        d.run_cli()
        mock_rsync.assert_not_called()
        assert any("daemon-reload" in str(c) for c in mock_ssh.call_args_list)

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.load_hosts")
    @patch("lib.deploy.decrypt_sops")
    def test_cli_deploy_pull_syncs_files(self, mock_sops, mock_hosts, mock_ssh,
                                         mock_opts, mock_rsync, tmp_path, monkeypatch):
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=docker.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            files=[("a.container.j2", "/etc/containers/systemd/a.container")],
        )
        mock_sops.return_value = {"host": "srv1"}
        mock_hosts.return_value = {"srv1": {"address": "s.example.com"}}
        monkeypatch.setattr(sys, "argv", ["deploy.py", "deploy", "--pull"])
        d.run_cli()
        mock_rsync.assert_called_once()
        assert any("podman pull docker.io/a:1" in str(c)
                   for c in mock_ssh.call_args_list)

    @patch("lib.deploy.rsync_file")
    @patch("lib.deploy.ssh_run")
    @patch("lib.deploy.load_hosts")
    @patch("lib.deploy.decrypt_sops")
    def test_cli_pull_accepts_instance_argument(self, mock_sops, mock_hosts, mock_ssh,
                                                mock_rsync, tmp_path, monkeypatch):
        (tmp_path / "a.container.j2").write_text("[Container]\nImage=docker.io/a:1\n")
        d = self._make_deployer(
            tmp_path,
            multi_instance=True,
            files=[("a.container.j2", "/etc/containers/systemd/a.container")],
        )
        mock_sops.return_value = {"instances": {"i1": {"host": "srv1"}}}
        mock_hosts.return_value = {"srv1": {"address": "s.example.com"}}
        monkeypatch.setattr(sys, "argv", ["deploy.py", "--pull", "i1"])
        d.run_cli()
        mock_rsync.assert_not_called()
        assert len(mock_ssh.call_args_list) == 1
        assert "podman pull docker.io/a:1" in mock_ssh.call_args[0][1]

    def test_cli_requires_command_or_action(self, tmp_path, monkeypatch):
        d = self._make_deployer(tmp_path)
        monkeypatch.setattr(sys, "argv", ["deploy.py"])
        with pytest.raises(SystemExit) as exc:
            d.run_cli()
        assert exc.value.code == 2

    def test_cli_standalone_rejects_restart_flags(self, tmp_path, monkeypatch):
        d = self._make_deployer(tmp_path)
        monkeypatch.setattr(sys, "argv", ["deploy.py", "--pull", "--no-restart"])
        with pytest.raises(SystemExit) as exc:
            d.run_cli()
        assert exc.value.code == 2

    # callable files/setup_dirs

    def test_render_callable_files(self, tmp_path, capsys):
        (tmp_path / "app.conf.j2").write_text("name={{ instance_name }}\n")

        def make_files(secrets, instance_name):
            return [("app.conf.j2", f"/opt/{instance_name}/conf")]

        d = self._make_deployer(tmp_path, files=make_files, multi_instance=True)
        from lib.jinja import create_jinja_env
        d.render({"instances": {"i1": {"host": "srv1"}}}, create_jinja_env(tmp_path), "i1")
        out = capsys.readouterr().out
        assert "/opt/i1/conf" in out

    def test_render_callable_files_static_list_fallback(self, tmp_path, capsys):
        (tmp_path / "app.conf.j2").write_text("host={{ host }}\n")
        d = self._make_deployer(tmp_path, files=[("app.conf.j2", "/opt/conf")])
        from lib.jinja import create_jinja_env
        d.render({"host": "srv1"}, create_jinja_env(tmp_path))
        out = capsys.readouterr().out
        assert "/opt/conf" in out

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_callable_files(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")

        def make_files(secrets, instance_name):
            return [("t.j2", f"/opt/{instance_name}/conf")]

        d = self._make_deployer(tmp_path, files=make_files, multi_instance=True)
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"instances": {"i1": {"host": "srv1"}}}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path), instance_name="i1")
        rsync_calls = [str(c) for c in mock_rsync.call_args_list]
        assert any("/opt/i1/conf" in c for c in rsync_calls)

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_callable_setup_dirs(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")

        def make_setup_dirs(secrets, instance_name):
            return [f"/opt/{instance_name}/data", f"/opt/{instance_name}/cache"]

        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            setup_dirs=make_setup_dirs,
            multi_instance=True,
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"instances": {"i1": {"host": "srv1"}}}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path), instance_name="i1")
        mkdir_calls = [str(c) for c in mock_ssh.call_args_list if "mkdir" in str(c)]
        assert any("/opt/i1/data" in c for c in mkdir_calls)
        assert any("/opt/i1/cache" in c for c in mkdir_calls)

    @patch("lib.deploy.rsync_file", return_value=True)
    @patch("lib.deploy._apply_opts")
    @patch("lib.deploy.ssh_run")
    def test_deploy_callable_setup_dirs_static_fallback(self, mock_ssh, mock_opts, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            setup_dirs=["/opt/static/data"],
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        mkdir_calls = [str(c) for c in mock_ssh.call_args_list if "mkdir" in str(c)]
        assert any("/opt/static/data" in c for c in mkdir_calls)

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    @patch("lib.deploy.ssh_run")
    def test_deploy_runs_pre_deploy_before_dirs(self, mock_ssh, mock_stat, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            setup_dirs=["/opt/svc"],
            pre_deploy="useradd svc",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        calls = [str(c) for c in mock_ssh.call_args_list]
        pre = next(i for i, c in enumerate(calls) if "useradd" in c)
        mkdir = next(i for i, c in enumerate(calls) if "mkdir" in c)
        assert pre < mkdir

    @patch("lib.deploy.rsync_file", return_value=False)
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    @patch("lib.deploy.ssh_run")
    def test_deploy_callable_pre_deploy(self, mock_ssh, mock_stat, mock_rsync, tmp_path):
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(
            tmp_path,
            files=[("t.j2", "/opt/conf")],
            pre_deploy=lambda secrets, instance_name: f"useradd {secrets['host']}",
        )
        from lib.jinja import create_jinja_env
        hosts = {"srv1": {"address": "s.example.com"}}
        secrets = {"host": "srv1"}
        d.deploy(hosts, secrets, create_jinja_env(tmp_path))
        assert any("useradd srv1" in str(c) for c in mock_ssh.call_args_list)


class TestDiff:
    def _make_deployer(self, tmp_path, **overrides):
        from lib.deploy import ServiceDeployer
        config = {
            "templates_dir": tmp_path,
            "secrets_file": Path("/tmp/s"),
            "files": [("t.j2", "/opt/conf")],
            **overrides,
        }
        return ServiceDeployer(config)

    @patch("lib.deploy.ssh_read_file", return_value="x\n")
    @patch("lib.deploy.ssh_read_stat", return_value=("root", "root", "0", "0", "644"))
    def test_diff_matches_file_permissions(self, mock_stat, mock_read, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path)
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is True
        out = capsys.readouterr().out
        assert "t (root:root, 0644)" in out

    @patch("lib.deploy.ssh_read_file", return_value="x\n")
    @patch("lib.deploy.ssh_read_stat", return_value=("root", "root", "0", "0", "600"))
    def test_diff_reports_permission_only_difference(self, mock_stat, mock_read, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path)
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is True
        out = capsys.readouterr().out
        assert "permissions differ" in out
        assert "remote: root:root, 600" in out
        assert "✓" not in out

    @patch("lib.deploy.ssh_read_file", return_value="x\n")
    @patch("lib.deploy.ssh_read_stat", return_value=None)
    def test_diff_reports_missing_file_permissions_difference(self, mock_stat, mock_read, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path)
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is True
        out = capsys.readouterr().out
        assert "permissions differ" in out
        assert "remote: missing" in out

    @patch("lib.deploy.ssh_read_file")
    def test_diff_reports_unreachable_host(self, mock_read, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        from lib.remote import RemoteError
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path)
        mock_read.side_effect = RemoteError("ssh: connect to host s.example.com port 22: Connection refused")
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is False
        captured = capsys.readouterr()
        assert "unreachable" in captured.err
        assert "srv1" in captured.out
        assert "✓" not in captured.out

    @patch("lib.deploy.ssh_readlink", return_value="/dev/null")
    def test_diff_reports_matching_symlink(self, mock_readlink, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
        )
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is True
        out = capsys.readouterr().out
        assert "✓" in out
        assert "/etc/systemd/user/foo.service -> /dev/null" in out

    @patch("lib.deploy.ssh_readlink", return_value="/old")
    def test_diff_reports_differing_symlink(self, mock_readlink, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
        )
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is True
        out = capsys.readouterr().out
        assert "/old -> /dev/null" in out

    @patch("lib.deploy.ssh_readlink")
    def test_diff_symlink_unreachable_host(self, mock_readlink, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        from lib.remote import RemoteError
        d = self._make_deployer(
            tmp_path,
            files=[],
            symlinks=[("/etc/systemd/user/foo.service", "/dev/null")],
        )
        mock_readlink.side_effect = RemoteError("ssh: connect to host s.example.com port 22: Connection refused")
        ok = d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert ok is False
        assert "unreachable" in capsys.readouterr().err

    @patch("lib.deploy.load_hosts")
    @patch("lib.deploy.decrypt_sops")
    @patch("lib.deploy.ssh_read_stat", return_value=("root", "root", "0", "0", "644"))
    @patch("lib.deploy.ssh_read_file")
    def test_diff_all_continues_after_unreachable(self, mock_read, mock_stat, mock_sops, mock_hosts, tmp_path, capsys, monkeypatch):
        from lib.remote import RemoteError
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path, multi_instance=True)
        mock_sops.return_value = {
            "instances": {"dead": {"host": "h1"}, "alive": {"host": "h2"}},
        }
        mock_hosts.return_value = {
            "h1": {"address": "1.1.1.1"},
            "h2": {"address": "2.2.2.2"},
        }

        def fake_read(target, path, port=22):
            if target == "root@1.1.1.1":
                raise RemoteError("ssh: connect to host 1.1.1.1 port 22: Connection refused")
            return "x\n"

        mock_read.side_effect = fake_read
        monkeypatch.setattr(sys, "argv", ["deploy.py", "diff", "--all"])

        with pytest.raises(SystemExit) as exc:
            d.run_cli()
        assert exc.value.code == 1

        captured = capsys.readouterr()
        assert "unreachable" in captured.err
        assert captured.err.endswith("---\n\033[1;33mResult:\033[0m\n1 of 2 unreachable: dead\n")
        assert "✓" in captured.out

    @patch("lib.deploy.subprocess.run")
    @patch("lib.deploy.ssh_read_file", return_value="old\n")
    def test_diff_labels_files_with_remote_path(self, mock_read, mock_run, tmp_path):
        from lib.jinja import create_jinja_env
        (tmp_path / "t.j2").write_text("new\n")
        d = self._make_deployer(tmp_path)
        d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        args = mock_run.call_args[0][0]
        labels = [args[i + 1] for i, part in enumerate(args) if part == "--label"]
        assert labels == ["/opt/conf", f"{tmp_path}/t.j2"]

    @patch("lib.deploy.ssh_read_file")
    def test_diff_multiline_ssh_error_keeps_layout(self, mock_read, tmp_path, capsys):
        from lib.jinja import create_jinja_env
        from lib.remote import RemoteError
        (tmp_path / "t.j2").write_text("x\n")
        d = self._make_deployer(tmp_path)
        warn = (
            "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
            "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            "IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!"
        )
        mock_read.side_effect = RemoteError(warn)
        d.diff({"srv1": {"address": "s.example.com"}}, {"host": "srv1"}, create_jinja_env(tmp_path))
        assert capsys.readouterr().err == f"\033[1;35munreachable\033[0m:\n{warn}\n"
