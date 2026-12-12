from pathlib import Path
import json
import os
import re
import subprocess
import sys

import pytest
from unittest.mock import patch, MagicMock

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__))))
import install


class TestCheckMinigrafPackage:
    @pytest.mark.parametrize("installed", [None, "2.0.2", "3.0.0a0", "3.0.0a1", "3.0.0"])
    def test_installs_exact_published_alpha(self, installed):
        with patch.object(install, "_venv_version", return_value=installed), \
                patch.object(install, "_venv_pip_install", return_value=True) as pip_install:
            assert install.check_minigraf_package() is True
        if installed == "3.0.0a0":
            pip_install.assert_not_called()
        else:
            pip_install.assert_called_once_with("minigraf==3.0.0a0", timeout=120)

    def test_returns_false_when_pip_fails(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1)
            result = install.check_minigraf_package()
        assert result is False


class TestCheckMcpPackage:
    def test_returns_true_when_already_installed(self):
        mock_result = MagicMock(returncode=0)
        with patch("subprocess.run", return_value=mock_result):
            assert install.check_mcp_package() is True

    def test_runs_pip_install_when_missing(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            result = install.check_mcp_package()
        assert mock_run.called

    def test_returns_false_when_pip_fails(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1)
            result = install.check_mcp_package()
        assert result is False


class TestCheckMcpServerImportable:
    def test_returns_true_when_mcp_server_importable(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        with patch("subprocess.run", return_value=mock_result):
            assert install.check_mcp_server_importable() is True

    def test_returns_false_when_import_fails(self):
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = b"No module named 'mcp_server'"
        with patch("subprocess.run", return_value=mock_result):
            assert install.check_mcp_server_importable() is False


class TestPluginVersion:
    """`.claude-plugin/plugin.json` is the only source, and there is no fallback.

    A wrong PLUGIN_VERSION is not inert. It names the cache directory Claude
    Code is told to copy the stub into, and `_build_plugin_stub` deletes every
    cache directory whose name is not it -- so a stale fallback deletes the
    working install and registers a path nothing will ever populate. Silently:
    the script prints a tick and exits 0.
    """

    def _repo_with(self, tmp_path, monkeypatch, contents):
        (tmp_path / ".claude-plugin").mkdir()
        (tmp_path / ".claude-plugin" / "plugin.json").write_text(contents)
        monkeypatch.setattr(install, "REPO_DIR", str(tmp_path))

    def test_reads_the_version_from_the_canonical_file(self, tmp_path, monkeypatch):
        self._repo_with(tmp_path, monkeypatch, '{"version": "9.9.9"}')
        assert install._plugin_version() == "9.9.9"

    def test_module_constant_matches_the_repo_file(self):
        with open(os.path.join(install.REPO_DIR, ".claude-plugin", "plugin.json")) as f:
            assert install.PLUGIN_VERSION == json.load(f)["version"]

    def test_refuses_when_plugin_json_is_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(install, "REPO_DIR", str(tmp_path))
        with pytest.raises(SystemExit) as exc:
            install._plugin_version()
        assert ".claude-plugin/plugin.json" in str(exc.value)

    def test_refuses_when_plugin_json_is_malformed(self, tmp_path, monkeypatch):
        self._repo_with(tmp_path, monkeypatch, "{not json")
        with pytest.raises(SystemExit):
            install._plugin_version()

    def test_refuses_when_the_version_key_is_absent(self, tmp_path, monkeypatch):
        self._repo_with(tmp_path, monkeypatch, '{"name": "temporal-reasoning"}')
        with pytest.raises(SystemExit):
            install._plugin_version()

    def test_refuses_when_the_version_is_empty(self, tmp_path, monkeypatch):
        self._repo_with(tmp_path, monkeypatch, '{"version": ""}')
        with pytest.raises(SystemExit):
            install._plugin_version()


class TestPyprojectPyModules:
    def test_parses_declared_modules(self):
        modules = install._pyproject_py_modules()
        assert "fact_index" in modules
        assert "mcp_server" in modules

    def test_returns_empty_list_when_file_missing(self, monkeypatch):
        monkeypatch.setattr(install, "REPO_DIR", "/nonexistent/path/xyz")
        assert install._pyproject_py_modules() == []


class TestCheckEditableInstallCurrent:
    def test_returns_true_when_no_editable_install_present(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1)  # pip show: not installed
            assert install.check_editable_install_current() is True
        assert mock_run.call_count == 1

    def test_returns_true_when_editable_install_resolves_all_modules(self, monkeypatch):
        monkeypatch.setattr(install, "_pyproject_py_modules", lambda: ["fact_index"])
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0),  # pip show: present
                MagicMock(returncode=0),  # import probe: resolves fine
            ]
            assert install.check_editable_install_current() is True
        assert mock_run.call_count == 2

    def test_refreshes_and_succeeds_when_mapping_has_drifted(self, monkeypatch):
        monkeypatch.setattr(install, "_pyproject_py_modules", lambda: ["fact_index"])
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0),  # pip show: present
                MagicMock(returncode=1),  # import probe: drifted (stale MAPPING)
                MagicMock(returncode=0),  # pip install -e .: succeeds
                MagicMock(returncode=0),  # import probe again: now resolves
            ]
            assert install.check_editable_install_current() is True
        assert mock_run.call_count == 4

    def test_returns_false_when_refresh_does_not_fix_it(self, monkeypatch):
        monkeypatch.setattr(install, "_pyproject_py_modules", lambda: ["fact_index"])
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0),  # pip show: present
                MagicMock(returncode=1),  # import probe: drifted
                MagicMock(returncode=0),  # pip install -e .: succeeds
                MagicMock(returncode=1),  # import probe again: still broken
            ]
            assert install.check_editable_install_current() is False


class TestUvxArgs:
    """uv rejects a prerelease that only a dependency asks for, so without an
    explicit minigraf requirement uvx installs an older release (#433)."""

    def test_names_minigraf_as_a_floor_not_a_pin(self):
        assert install._UVX_ARGS == [
            "--with", f"minigraf>={install._MINIGRAF_VERSION}",
            "temporal-reasoning[git-ingestion]",
        ]

    def test_readme_shows_the_same_invocation(self):
        readme = (Path(install.REPO_DIR) / "README.md").read_text(encoding="utf-8")
        blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", readme, re.DOTALL)
                  if '"uvx"' in b]
        assert len(blocks) == 1
        assert blocks[0]["mcpServers"]["temporal-reasoning"]["args"] == install._UVX_ARGS


class TestSetupMcpJson:
    def test_writes_the_uvx_invocation(self, tmp_path):
        install.setup_mcp_json(str(tmp_path))
        with open(tmp_path / ".mcp.json") as f:
            config = json.load(f)
        args = config["mcpServers"]["temporal-reasoning"]["args"]
        assert args == install._UVX_ARGS

    def test_sets_index_path_alongside_graph_path(self, tmp_path):
        install.setup_mcp_json(str(tmp_path))
        with open(tmp_path / ".mcp.json") as f:
            config = json.load(f)
        env = config["mcpServers"]["temporal-reasoning"]["env"]
        assert env["MINIGRAF_INDEX_PATH"] == f"{env['MINIGRAF_GRAPH_PATH']}.fts.sqlite3"

    def test_upgrade_preserves_custom_settings_and_reports_changed_keys(self, tmp_path, capsys):
        path = tmp_path / ".mcp.json"
        env = {
            "MINIGRAF_GRAPH_PATH": "../private.graph",
            "MINIGRAF_INDEX_PATH": "../indexes/custom.sqlite3",
            "MINIGRAF_NO_AUTO_INGEST": "1",
            "MINIGRAF_GIT_BRANCH": "origin/4.0",
            "CUSTOM_TOKEN": "private-value",
        }
        server = {"type": "stdio", "command": "python", "args": ["old.py"], "env": env}
        config = {"mcpServers": {"temporal-reasoning": server, "other": {"command": "other"}}}
        path.write_text(json.dumps(config))

        assert install.setup_mcp_json(str(tmp_path))
        server.update(command="uvx", args=install._UVX_ARGS)
        assert json.loads(path.read_text()) == config
        output = capsys.readouterr().out
        assert "command" in output and "args" in output
        assert "private-value" not in output

        # A repeat installation should also preserve the user's JSON formatting.
        formatted = json.dumps(config, indent=4)
        path.write_text(formatted)
        assert install.setup_mcp_json(str(tmp_path))
        assert path.read_text() == formatted

    @pytest.mark.parametrize("existing_key, existing_value, added_key", [
        ("MINIGRAF_GRAPH_PATH", "../private.graph", "MINIGRAF_INDEX_PATH"),
        ("MINIGRAF_INDEX_PATH", "../custom.sqlite3", "MINIGRAF_GRAPH_PATH"),
    ])
    def test_adds_only_the_missing_path(self, tmp_path, capsys, existing_key, existing_value, added_key):
        path = tmp_path / ".mcp.json"
        server = {"env": {existing_key: existing_value}}
        path.write_text(json.dumps({"mcpServers": {"temporal-reasoning": server}}))

        assert install.setup_mcp_json(str(tmp_path))
        env = json.loads(path.read_text())["mcpServers"]["temporal-reasoning"]["env"]
        assert env[existing_key] == existing_value
        graph = env["MINIGRAF_GRAPH_PATH"]
        if added_key == "MINIGRAF_INDEX_PATH":
            assert env[added_key] == f"{graph}.fts.sqlite3"
        else:
            assert graph == str(tmp_path / "memory.graph")
        assert f"env.{added_key}" in capsys.readouterr().out

    @pytest.mark.parametrize("contents", [
        "{", "[]", '{"mcpServers": []}', '{"mcpServers": {"temporal-reasoning": null}}',
        '{"mcpServers": {"temporal-reasoning": {"env": ["CUSTOM=value"]}}}',
    ])
    def test_leaves_unmergeable_configuration_intact(self, tmp_path, contents):
        path = tmp_path / ".mcp.json"
        path.write_text(contents)
        assert install.setup_mcp_json(str(tmp_path)) is False
        assert path.read_text() == contents


class TestBuildPluginStub:
    def test_stub_mcp_json_writes_the_uvx_invocation(self, tmp_path, monkeypatch):
        monkeypatch.setattr(install.os.path, "expanduser", lambda p: str(tmp_path))
        stub_dir = install._build_plugin_stub()
        with open(install.os.path.join(stub_dir, ".mcp.json")) as f:
            config = json.load(f)
        args = config["mcpServers"]["temporal-reasoning"]["args"]
        assert args == install._UVX_ARGS


class TestSyncLists:
    def test_mcp_server_in_files_to_sync(self):
        assert "mcp_server.py" in install.FILES_TO_SYNC

    def test_minigraf_not_in_files_to_sync(self):
        assert "minigraf.py" not in install.FILES_TO_SYNC

    def test_hooks_in_dirs_to_sync(self):
        assert "hooks" in install.DIRS_TO_SYNC


class TestResolveHarness:
    def test_missing_harness_returns_none(self):
        assert install._resolve_harness([]) is None

    def test_missing_harness_value_returns_none(self):
        assert install._resolve_harness(["--harness"]) is None

    def test_invalid_harness_value_returns_none(self):
        assert install._resolve_harness(["--harness", "vim"]) is None

    def test_valid_claude_code_harness(self):
        assert install._resolve_harness(["--harness", "claude-code"]) == "claude-code"

    def test_valid_opencode_harness(self):
        assert install._resolve_harness(["--harness", "opencode"]) == "opencode"

    def test_valid_codex_harness(self):
        assert install._resolve_harness(["--harness", "codex"]) == "codex"

    def test_harness_value_alongside_other_flags(self):
        argv = ["--target", "/some/path", "--harness", "codex", "--force"]
        assert install._resolve_harness(argv) == "codex"


class TestGetTargetDir:
    def test_harness_value_not_mistaken_for_target_dir(self, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["install.py", "--harness", "codex"])
        assert install._get_target_dir() == install.os.getcwd()

    def test_explicit_target_still_works_with_harness(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            sys, "argv",
            ["install.py", "--harness", "opencode", "--target", str(tmp_path)],
        )
        assert install._get_target_dir() == install.os.path.abspath(str(tmp_path))

    def test_bare_positional_path_still_works_with_harness(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            sys, "argv",
            ["install.py", "--harness", "claude-code", str(tmp_path)],
        )
        assert install._get_target_dir() == install.os.path.abspath(str(tmp_path))


class TestSyncFilesHarnessScoping:
    @pytest.mark.parametrize("harness,expected_dir,other_dirs", [
        ("claude-code", ".claude/skills/temporal-reasoning",
         [".agents/skills/temporal-reasoning", ".opencode/skills/temporal-reasoning",
          "skills/temporal-reasoning"]),
        ("opencode", ".opencode/skills/temporal-reasoning",
         [".agents/skills/temporal-reasoning", ".claude/skills/temporal-reasoning",
          "skills/temporal-reasoning"]),
        ("codex", ".agents/skills/temporal-reasoning",
         [".opencode/skills/temporal-reasoning", ".claude/skills/temporal-reasoning",
          "skills/temporal-reasoning"]),
    ])
    def test_only_selected_harness_dir_is_written(self, tmp_path, harness, expected_dir, other_dirs):
        install._sync_files(str(tmp_path), harness)
        assert (tmp_path / expected_dir / "SKILL.md").exists()
        for other in other_dirs:
            assert not (tmp_path / other).exists()

    def test_does_not_touch_preexisting_root_skills_dir(self, tmp_path):
        """Acceptance criterion (#132): a pre-existing root-level skills/ directory
        must not be overwritten, moved, or deleted by any harness's install."""
        preexisting = tmp_path / "skills" / "temporal-reasoning" / "SKILL.md"
        preexisting.parent.mkdir(parents=True)
        preexisting.write_text("pre-existing sentinel content")

        for harness in install.SUPPORTED_HARNESSES:
            install._sync_files(str(tmp_path), harness)

        assert preexisting.read_text() == "pre-existing sentinel content"


class TestMainHarnessGating:
    def _patch_common(self, monkeypatch):
        monkeypatch.setattr(install, "ensure_venv", lambda: True)
        monkeypatch.setattr(install, "check_python_version", lambda: True)
        monkeypatch.setattr(install, "check_minigraf_package", lambda: True)
        monkeypatch.setattr(install, "check_mcp_package", lambda: True)
        monkeypatch.setattr(install, "check_tree_sitter_packages", lambda: True)
        monkeypatch.setattr(install, "check_mcp_server_importable", lambda: True)
        monkeypatch.setattr(install, "check_editable_install_current", lambda: True)

    def test_non_claude_harness_skips_claude_specific_setup(self, monkeypatch, tmp_path):
        self._patch_common(monkeypatch)
        mcp_json = MagicMock(return_value=True)
        settings_json = MagicMock(return_value=True)
        settings_local = MagicMock(return_value=True)
        register = MagicMock(return_value=True)
        monkeypatch.setattr(install, "setup_mcp_json", mcp_json)
        monkeypatch.setattr(install, "setup_claude_settings_json", settings_json)
        monkeypatch.setattr(install, "setup_claude_settings", settings_local)
        monkeypatch.setattr(install, "register_plugin_with_claude", register)

        install.main(str(tmp_path), "opencode")

        mcp_json.assert_not_called()
        settings_json.assert_not_called()
        settings_local.assert_not_called()
        register.assert_not_called()

    def test_claude_code_harness_runs_claude_specific_setup(self, monkeypatch, tmp_path):
        self._patch_common(monkeypatch)
        mcp_json = MagicMock(return_value=True)
        settings_json = MagicMock(return_value=True)
        settings_local = MagicMock(return_value=True)
        register = MagicMock(return_value=True)
        monkeypatch.setattr(install, "setup_mcp_json", mcp_json)
        monkeypatch.setattr(install, "setup_claude_settings_json", settings_json)
        monkeypatch.setattr(install, "setup_claude_settings", settings_local)
        monkeypatch.setattr(install, "register_plugin_with_claude", register)

        install.main(str(tmp_path), "claude-code")

        mcp_json.assert_called_once_with(str(tmp_path))
        settings_json.assert_called_once_with(str(tmp_path))
        settings_local.assert_called_once_with(str(tmp_path))
        register.assert_called_once()

    def test_update_failure_marks_setup_incomplete_for_claude_code(self, monkeypatch, tmp_path, capsys):
        self._patch_common(monkeypatch)
        monkeypatch.setattr(install, "setup_mcp_json", lambda *_: True)
        monkeypatch.setattr(install, "setup_claude_settings_json", lambda *_: True)
        monkeypatch.setattr(install, "setup_claude_settings", lambda *_: True)
        monkeypatch.setattr(install, "register_plugin_with_claude", lambda: True)

        with pytest.raises(SystemExit) as exc_info:
            install.main(str(tmp_path), "claude-code", update_ok=False)

        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "Setup incomplete" in out
        assert "Setup complete!" not in out

    def test_update_failure_marks_setup_incomplete_for_non_claude_harness(self, monkeypatch, tmp_path, capsys):
        self._patch_common(monkeypatch)

        with pytest.raises(SystemExit) as exc_info:
            install.main(str(tmp_path), "opencode", update_ok=False)

        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "Setup incomplete" in out
        assert "Setup complete!" not in out

    def test_update_ok_true_still_completes_normally(self, monkeypatch, tmp_path, capsys):
        self._patch_common(monkeypatch)
        monkeypatch.setattr(install, "setup_mcp_json", lambda *_: True)
        monkeypatch.setattr(install, "setup_claude_settings_json", lambda *_: True)
        monkeypatch.setattr(install, "setup_claude_settings", lambda *_: True)
        monkeypatch.setattr(install, "register_plugin_with_claude", lambda: True)

        install.main(str(tmp_path), "claude-code", update_ok=True)

        out = capsys.readouterr().out
        assert "Setup complete!" in out


class TestHookTimeoutsAreSeconds:
    """Claude Code reads a command hook's `timeout` in SECONDS (#344). The
    installer wrote 5000/10000 believing milliseconds, i.e. an 83-minute and
    a 2.8-hour bound: one prepare_hook run was observed at 32 minutes before
    the user cancelled it."""

    @staticmethod
    def _timeouts(settings):
        return {
            event: [h["timeout"] for e in settings["hooks"][event] for h in e["hooks"]]
            for event in ("UserPromptSubmit", "Stop")
        }

    def test_fresh_install_writes_second_valued_timeouts(self, tmp_path):
        assert install.setup_claude_settings(str(tmp_path))
        settings = json.loads((tmp_path / ".claude" / "settings.local.json").read_text())
        assert self._timeouts(settings) == {"UserPromptSubmit": [30], "Stop": [60]}

    def test_reinstall_corrects_a_millisecond_valued_timeout(self, tmp_path):
        # The path every existing user takes: the entry already references our
        # scripts, so it is updated in place rather than appended.
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        old = {"hooks": {
            event: [{"matcher": "", "hooks": [{"type": "command",
                                               "command": f"python /x/hooks/{script}",
                                               "timeout": ms}]}]
            for event, (script, ms) in
            {"UserPromptSubmit": ("prepare_hook.py", 5000), "Stop": ("finalize_hook.py", 10000)}.items()
        }}
        (claude_dir / "settings.local.json").write_text(json.dumps(old))
        assert install.setup_claude_settings(str(tmp_path))
        settings = json.loads((claude_dir / "settings.local.json").read_text())
        assert self._timeouts(settings) == {"UserPromptSubmit": [30], "Stop": [60]}

    def test_sample_config_matches_installer(self):
        with open(os.path.join(install.REPO_DIR, "hooks", "claude-code.json")) as f:
            sample = json.load(f)
        assert self._timeouts(sample) == {"UserPromptSubmit": [30], "Stop": [60]}


class TestCodexRegistration:
    _patch_common = TestMainHarnessGating._patch_common
    def test_main_registers_project_server_and_is_idempotent(self, monkeypatch, tmp_path):
        try:
            import tomllib
        except ImportError:
            from pip._vendor import tomli as tomllib
        self._patch_common(monkeypatch)
        config = tmp_path / '.codex' / 'config.toml'
        config.parent.mkdir()
        original = '# keep my settings\nmodel = "example"\n[mcp_servers.other]\ncommand = "other"\n'
        config.write_text(original)
        install.main(str(tmp_path), 'codex')
        first = config.read_text()
        assert first.startswith(original)
        server = tomllib.loads(first)['mcp_servers']['temporal-reasoning']
        assert server['command'] == install.VENV_PYTHON
        assert server['args'] == [str(Path(install.REPO_DIR) / 'mcp_server.py')]
        assert server['cwd'] == str(tmp_path)
        assert server['env']['MINIGRAF_GRAPH_PATH'] == str(tmp_path / 'memory.graph')
        install.main(str(tmp_path), 'codex')
        assert config.read_text() == first

    def test_invalid_config_is_not_overwritten_or_reported_success(self, monkeypatch, tmp_path, capsys):
        self._patch_common(monkeypatch)
        config = tmp_path / '.codex' / 'config.toml'
        config.parent.mkdir()
        config.write_text('broken = [')
        with pytest.raises(SystemExit):
            install.main(str(tmp_path), 'codex')
        assert config.read_text() == 'broken = ['
        assert 'Setup complete!' not in capsys.readouterr().out

    def test_existing_server_settings_are_preserved(self, monkeypatch, tmp_path):
        self._patch_common(monkeypatch)
        config = tmp_path / '.codex' / 'config.toml'
        config.parent.mkdir()
        original = '[mcp_servers."temporal-reasoning"]\ncommand = "custom-python"\nenabled = false\n'
        config.write_text(original)
        install.main(str(tmp_path), 'codex')
        assert config.read_text().startswith(original)

    def test_template_has_codex_command_shape(self):
        try:
            import tomllib
        except ImportError:
            from pip._vendor import tomli as tomllib
        template = Path(install.REPO_DIR, 'hooks', 'codex.toml').read_text()
        parsed = tomllib.loads(template)
        server = parsed['mcp_servers']['temporal-reasoning']
        assert isinstance(server['command'], str)
        assert isinstance(server['args'], list)
        assert '.codex/config.toml' in template
        assert set(parsed['hooks']) == {'UserPromptSubmit', 'Stop'}

    def test_new_project_gets_config_without_claude_files(self, monkeypatch, tmp_path):
        self._patch_common(monkeypatch)
        install.main(str(tmp_path), 'codex')
        assert (tmp_path / '.codex/config.toml').is_file()
        assert not (tmp_path / '.claude').exists()
        assert not (tmp_path / '.mcp.json').exists()

    @pytest.mark.parametrize('text', [
        'mcp_servers = {}\n',  # Inline tables cannot be extended with subtables.
        '[mcp_servers."temporal-reasoning"]\ncommand = ["python", "server.py"]\n',
    ])
    def test_unsupported_existing_config_is_preserved(self, monkeypatch, tmp_path, text):
        self._patch_common(monkeypatch)
        config = tmp_path / '.codex/config.toml'
        config.parent.mkdir()
        config.write_text(text)
        with pytest.raises(SystemExit):
            install.main(str(tmp_path), 'codex')
        assert config.read_text() == text

    def test_failed_checks_do_not_register_server(self, monkeypatch, tmp_path):
        self._patch_common(monkeypatch)
        monkeypatch.setattr(install, 'check_mcp_package', lambda: False)
        with pytest.raises(SystemExit):
            install.main(str(tmp_path), 'codex')
        assert not (tmp_path / '.codex').exists()
