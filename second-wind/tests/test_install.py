import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, HOME=str(self.root))
        self.env.pop('CODEX_HOME', None)
        self.env.pop('SW_HOME', None)

    def tearDown(self):
        self.temp.cleanup()

    def install(self, *args):
        return subprocess.run([str(ROOT/'install.sh'), *map(str,args)],
                              capture_output=True,text=True,env=self.env)

    def test_default_and_legacy_destination(self):
        result = self.install('--claude')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((self.root/'.claude/skills/second-wind/SKILL.md').is_file())
        self.assertFalse((self.root/'.codex').exists())
        result = self.install(self.root/'legacy')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((self.root/'legacy/second-wind/SKILL.md').is_file())

    def test_both_copy_reinstall_and_no_config_changes(self):
        config = self.root/'.codex-wind/config.json'
        config.parent.mkdir()
        config.write_text('keep me')
        for _ in range(2):
            result = self.install('--both')
            self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((self.root/'.claude/skills/second-wind/SKILL.md').is_file())
        self.assertTrue((self.root/'.agents/skills/second-wind/scripts/codex_wind.py').is_file())
        self.assertEqual(config.read_text(),'keep me')

    def test_codex_only_and_link(self):
        result = self.install('--codex','--link')
        self.assertEqual(result.returncode,0,result.stderr)
        target = self.root/'.agents/skills/second-wind'
        self.assertTrue(target.is_symlink())
        self.assertEqual(target.resolve(),ROOT/'second-wind')
        self.assertFalse((self.root/'.claude').exists())
        self.assertEqual(self.install('--codex','--link').returncode,0)

    def test_upgrade_repairs_existing_readers_without_starting_or_adding_a_timer(self):
        state = self.root / ".second-wind"
        state.mkdir()
        cfg = state / "config.json"
        cfg.write_text('{"version":4}')
        runtime = state / "runtime"
        self.assertEqual(self.install("--both").returncode, 0)
        self.assertFalse(runtime.exists())
        runtime.mkdir()
        refresh = runtime / "usage-refresh.sh"
        refresh.write_text("#!/bin/sh\nexit 1\n")
        source = ROOT / "second-wind/scripts/swlib.py"
        old = runtime / "swlib.py"
        old.write_bytes(b"x" * source.stat().st_size)
        self.assertEqual(self.install("--both", "--dry-run").returncode, 0)
        self.assertFalse((runtime / "codex_client.py").exists())
        done = self.install("--both")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((runtime / "codex_client.py").is_file())
        self.assertEqual(old.read_bytes(), source.read_bytes())
        self.assertEqual(cfg.read_text(), '{"version":4}')
        self.assertFalse((self.root / "Library/LaunchAgents").exists())
        self.assertFalse((state / "log").exists())

    def test_empty_runtime_folder_is_repaired_only_for_configured_installs(self):
        state = self.root / ".second-wind"
        runtime = state / "runtime"
        runtime.mkdir(parents=True)
        self.assertEqual(self.install("--codex").returncode, 0)
        self.assertEqual(list(runtime.iterdir()), [])
        (state / "config.json").write_text('{"version":4}')
        self.assertEqual(self.install("--codex").returncode, 0)
        self.assertTrue((runtime / "codex_client.py").is_file())
        self.assertFalse((self.root / "Library/LaunchAgents").exists())

    def test_new_codex_install_has_metadata_and_a_working_private_launcher(self):
        result = self.install("--codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        skill = self.root / ".agents/skills/second-wind"
        self.assertTrue((skill / "agents/openai.yaml").is_file())
        self.assertFalse((self.root / ".codex").exists())
        cli = self.root / ".second-wind/bin/second-wind"
        self.assertTrue(cli.is_symlink())
        self.assertIn(str(cli) + " start", result.stdout)
        check = subprocess.run([str(cli), "--version"], env=self.env, capture_output=True, text=True)
        self.assertEqual(check.stdout.strip(), "second-wind " + (skill / "VERSION").read_text().strip())
        self.assertEqual(self.install("--uninstall", "--yes").returncode, 0)
        self.assertFalse(cli.is_symlink())
        self.assertFalse(skill.exists())

    def test_existing_legacy_link_and_custom_directory_are_kept(self):
        for parent in (self.root / ".codex/skills", self.root / "my custom skills"):
            self.assertEqual(self.install("--codex", "--codex-dir", parent, "--link").returncode, 0)
            self.assertEqual(self.install("--codex").returncode, 0)
            self.assertTrue((parent / "second-wind").is_symlink())
            self.assertFalse((self.root / ".agents").exists())
        self.assertEqual(self.install("--codex", "--copy").returncode, 0)
        self.assertFalse((parent / "second-wind").is_symlink())
        self.assertTrue((parent / "second-wind/SKILL.md").exists())

    def test_unrelated_target_prevents_either_install(self):
        other = self.root / ".agents/skills/second-wind"
        other.mkdir(parents=True)
        (other / "notes").write_text("mine")
        for flags in (("--both", "--dry-run"), ("--both",)):
            self.assertEqual(self.install(*flags).returncode, 2)
            self.assertEqual((other / "notes").read_text(), "mine")
            self.assertFalse((self.root / ".claude").exists())

    def test_uninstall_leaves_an_unrelated_link_and_launcher_alone(self):
        directory = self.root / ".agents/skills"
        directory.mkdir(parents=True)
        link = directory / "second-wind"
        link.symlink_to(self.root)
        cli = self.root / ".second-wind/bin/second-wind"
        cli.parent.mkdir(parents=True)
        cli.write_text("mine")
        self.assertEqual(self.install("--codex").returncode, 2)
        self.assertEqual(self.install("--uninstall", "--yes").returncode, 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual(cli.read_text(), "mine")

    def test_refuses_to_replace_source(self):
        result = self.install('--codex', ROOT)
        self.assertEqual(result.returncode,2)
        self.assertTrue((ROOT/'second-wind/SKILL.md').is_file())

    def test_custom_homes_and_paths_with_spaces(self):
        self.env['CODEX_HOME'] = str(self.root/'custom codex')
        result = self.install('--both','--claude-dir',self.root/'Claude skills')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((self.root/'custom codex/skills/second-wind/SKILL.md').is_file())
        self.assertTrue((self.root/'Claude skills/second-wind/SKILL.md').is_file())

    def test_one_detected_harness_is_selected_without_input(self):
        self.env['PATH']='/usr/bin:/bin'
        (self.root/'.codex').mkdir()
        result=self.install()
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((self.root/'.agents/skills/second-wind/SKILL.md').exists())
        self.assertFalse((self.root/'.claude').exists())

    def test_ambiguous_detection_requires_a_flag_without_terminal(self):
        self.env['PATH']='/usr/bin:/bin'
        (self.root/'.codex').mkdir()
        (self.root/'.claude').mkdir()
        result=self.install()
        self.assertEqual(result.returncode,2)
        self.assertIn('non-interactive',result.stderr)
        self.assertFalse((self.root/'.claude/skills').exists())

    def test_both_hosts_load_identical_skill_and_archive_legacy(self):
        old=self.root/'.codex/skills/codex-wind'
        old.mkdir(parents=True)
        (old/'SKILL.md').write_text('---\nname: codex-wind\n---\nlegacy')
        result=self.install('--both')
        self.assertEqual(result.returncode,0,result.stderr)
        a=self.root/'.claude/skills/second-wind/SKILL.md'
        b=self.root/'.codex/skills/second-wind/SKILL.md'
        self.assertEqual(a.read_bytes(),b.read_bytes())
        self.assertIn('name: second-wind',b.read_text())
        self.assertFalse(old.exists())
        backups=list((self.root/'.second-wind/backups').glob('codex-wind-install-*'))
        self.assertIn('legacy',(backups[0]/'SKILL.md').read_text())

    def test_interactive_install_offers_both_hosts(self):
        import importlib.util
        from unittest import mock
        spec=importlib.util.spec_from_file_location('wind_installer',ROOT/'install.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        args=['install.py','--claude-dir',str(self.root/'claude'),'--codex-dir',str(self.root/'codex')]
        with mock.patch('sys.argv',args), mock.patch('sys.stdin.isatty',return_value=True), mock.patch('builtins.input',return_value='3'):
            with mock.patch.dict(os.environ, self.env, clear=True):
                module.main()
        self.assertTrue((self.root/'claude/second-wind/SKILL.md').exists())
        self.assertTrue((self.root/'codex/second-wind/SKILL.md').exists())
