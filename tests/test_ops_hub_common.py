"""ops\\hub-common.ps1: which data dir counts as "the default one", and whose a command line is.

A script that Windows starts without -HubDir (a scheduled task, and the supervisor it runs) uses
<home>\\.claude-hub of the home folder Windows gives the account, whatever %USERPROFILE% says in
the window that registered or looks for it. So under a fake home (a trial run) no data dir is the
default one: every script gets -HubDir, and a task or a supervisor without -HubDir (the real
install's) is never taken for the trial's own.

Windows PowerShell 5.1 on a fake home; every run is a dry run or only prints (Task Scheduler is
never asked, nothing is started, and config.json of the real home is never read).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "ops"
PS = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
NO_HUBDIR = '-NoProfile -File "C:\\x\\ops\\start-hub.ps1"'

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not PS.is_file(), reason="Windows PowerShell 5.1 is needed")


def run_ps(script: Path, *args, home: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("CLAUDE", "ANTHROPIC_"))}
    env["USERPROFILE"] = str(home)
    return subprocess.run([str(PS), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                           *[str(a) for a in args]], capture_output=True, env=env, timeout=120, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL)


@pytest.fixture
def home(tmp_path):
    """A fake home whose .claude-hub (named like the standard data dir) holds a small config.json."""
    h = tmp_path / "home"
    data = h / ".claude-hub"
    data.mkdir(parents=True)
    (data / "config.json").write_text(json.dumps({
        "api_token": "t" * 32, "hook_secret": "h" * 32, "port": 18787,
        "task_name": "TrialHubTask", "rc_task_name": "TrialRcTask", "connector_task_name": "TrialConnTask",
        "profiles": [{"id": "team", "config_dir": str(h / ".claude-team"), "remote_control": True}]}), encoding="utf-8")
    return h


def ask(tmp_path: Path, home: Path, lines: str) -> list[str]:
    script = tmp_path / "ask.ps1"
    script.write_text("param([string]$Common)\n. $Common\n" + lines, encoding="ascii")
    p = run_ps(script, "-Common", OPS / "hub-common.ps1", home=home)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout.split()


def test_under_a_fake_home_a_command_line_without_hubdir_is_not_ours(home, tmp_path):
    out = ask(tmp_path, home,
              "$hub = Get-HubSettings\n"                                    # <fake home>\.claude-hub
              "[string]($hub.DataDir -ieq (Join-Path $env:USERPROFILE '.claude-hub'))\n"
              "[string]$hub.DataDirIsDefault\n"
              "[string](Test-HubDataDirArg '%s' $hub)\n"
              "[string](Test-HubDataDirArg ('%s -HubDir \"' + $hub.DataDir + '\"') $hub)\n"
              "$task = [pscustomobject]@{ Actions = @([pscustomobject]@{ Execute = 'conhost.exe'; Arguments = '%s' }) }\n"
              "[string](Test-HubTaskIsOurs $task 'C:\\x\\ops\\start-hub.ps1' $hub)\n"
              % (NO_HUBDIR, NO_HUBDIR, NO_HUBDIR))
    # the trial's data dir, not the default one; not ours without -HubDir, ours with it; nor is such a task
    assert out == ["True", "False", "False", "True", "False"]


def test_the_default_data_dir_is_the_real_home_folders(home, tmp_path):
    """Where the home folder is the one Windows gives the account (here: said so to the script),
    its .claude-hub is the default data dir, and a command line without -HubDir means it."""
    out = ask(tmp_path, home,
              "function Get-HubRealHome { $env:USERPROFILE }\n"
              "$hub = Get-HubSettings\n"
              "[string]$hub.DataDirIsDefault\n"
              "[string](Test-HubDataDirArg '%s' $hub)\n"
              "$other = Get-HubSettings -DataDir (Join-Path $env:USERPROFILE 'elsewhere')\n"
              "[string]$other.DataDirIsDefault\n"
              "[string](Test-HubDataDirArg '%s' $other)\n"
              "function Get-HubRealHome { '' }\n"                           # Windows does not say: nothing is the default
              "[string](Get-HubSettings).DataDirIsDefault\n" % (NO_HUBDIR, NO_HUBDIR))
    assert out == ["True", "True", "False", "False", "False"]


def test_the_real_home_is_not_read_from_the_environment(home, tmp_path):
    out = ask(tmp_path, home,
              "[string]((Get-HubHome) -ieq $env:USERPROFILE)\n"
              "[string][bool](Get-HubRealHome)\n"
              "[string]((Get-HubRealHome) -ieq $env:USERPROFILE)\n")
    assert out == ["True", "True", "False"]


def test_tasks_registered_under_a_fake_home_always_name_the_data_dir(home):
    """register-tasks.ps1 and start-connector.ps1 -Register, dry runs: the task's command line
    carries -HubDir although the data dir is <that home>\\.claude-hub. Without it the task would
    run on the real home folder's data dir at the next sign-in."""
    data = home / ".claude-hub"
    p = run_ps(OPS / "register-tasks.ps1", "-DryRun", home=home)
    assert p.returncode == 0, p.stdout + p.stderr
    lines = [ln for ln in p.stdout.splitlines() if "conhost.exe" in ln]
    assert len(lines) == 2 and "would register task TrialHubTask" in p.stdout and "TrialRcTask" in p.stdout
    assert all(ln.rstrip().endswith('-HubDir "%s"' % data) for ln in lines), p.stdout
    p = run_ps(OPS / "start-connector.ps1", "-Register", "-DryRun", home=home)
    assert p.returncode == 0, p.stdout + p.stderr
    lines = [ln for ln in p.stdout.splitlines() if "conhost.exe" in ln]
    assert len(lines) == 1 and lines[0].rstrip().endswith('-HubDir "%s"' % data), p.stdout


def test_a_task_that_starts_with_the_pc_begins_with_the_protected_launcher(home):
    """register-tasks.ps1 -Start boot, dry run: cmd takes the .NET variables out and starts
    start.ps1 in Program Files; the hub's script and data dir are its arguments."""
    data = home / ".claude-hub"
    p = run_ps(OPS / "register-tasks.ps1", "-DryRun", "-Start", "boot", home=home)
    assert p.returncode == 0, p.stdout + p.stderr
    lines = [ln.strip() for ln in p.stdout.splitlines() if "start.ps1" in ln]
    launcher = Path(os.environ["ProgramFiles"]) / "ClaudeHub" / "start.ps1"
    assert len(lines) == 2 and "conhost" not in p.stdout, p.stdout
    for line, script in zip(lines, ("start-hub.ps1", "start-rc.ps1")):
        assert 'cmd.exe /d /e:on /v:off /s /c "set "COR_ENABLE_PROFILING=" & ' in line
        assert line.endswith('-File "%s" -Script "%s" -HubDir "%s""' % (launcher, OPS / script, data)), line
    p = run_ps(OPS / "register-tasks.ps1", "-DryRun", "-Start", "logon", home=home)
    assert "start.ps1" not in p.stdout and p.stdout.count("conhost.exe") == 2


@pytest.fixture
def launcher(tmp_path):
    """start.ps1 as register-tasks.ps1 puts it together (there with rights that only the workflow can test)."""
    file = tmp_path / "launcher dir" / "start.ps1"
    file.parent.mkdir()
    text = (OPS / "boot-launcher.ps1").read_text(encoding="ascii")
    file.write_text(text.replace("# {{limited.ps1}}", (OPS / "limited.ps1").read_text(encoding="ascii")), encoding="utf-8-sig")
    return file


@pytest.mark.parametrize("elevated", [False, True])
def test_the_launcher_starts_the_script_and_hands_everything_on(home, launcher, tmp_path, elevated):
    """Arguments, variables and exit code go through. With elevated, IsInRole is answered "yes" (the test
    itself has no such rights), so the way of a real start is taken: compile, then a limited process."""
    if elevated:
        text = launcher.read_text(encoding="utf-8-sig")
        asked = "$me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"
        assert text.count(asked) == 1
        launcher.write_text(text.replace(asked, "$true"), encoding="utf-8-sig")
    folder = tmp_path / "a hub's & folder"
    folder.mkdir()
    script, out = folder / "start-hub.ps1", folder / "out.json"
    script.write_text("param([string]$HubDir)\n"
                      "@{ dir = $HubDir; tmp = $env:TMP; temp = $env:TEMP; modules = $env:PSModulePath; cache = \"$env:PSModuleAnalysisCachePath\" } |\n"
                      "    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'out.json') -Encoding ASCII\n"
                      "exit 7\n", encoding="ascii")
    p = run_ps(launcher, "-Script", script, "-HubDir", folder, home=home)
    log = launcher.with_name("start.log")
    said = log.read_text(encoding="utf-8") if log.exists() else ""
    assert p.returncode == 7 and "ended with exit code 7" in said, p.stdout + p.stderr + said
    got = json.loads(out.read_text(encoding="ascii"))
    assert Path(got["dir"]) == folder and got["cache"] == ""
    assert not any(str(launcher.parent).lower() in got[k].lower() for k in ("tmp", "temp"))
    assert ";" in got["modules"]                                  # not only Windows' own folder any more
    assert (launcher.parent / "tmp").exists() is elevated


def test_the_launcher_starts_nothing_when_it_cannot_give_the_rights_up(home, launcher, tmp_path):
    text = launcher.read_text(encoding="utf-8-sig")
    for old, new in (("$me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)", "$true"),
                     ("IntPtr token = Token();", 'IntPtr token = Token(); if (cwd != null) throw new Exception("no");')):
        assert text.count(old) == 1
        text = text.replace(old, new)
    launcher.write_text(text, encoding="utf-8-sig")
    script = tmp_path / "start-hub.ps1"
    script.write_text("Set-Content -LiteralPath (Join-Path $PSScriptRoot 'ran.txt') 'x'\n", encoding="ascii")
    p = run_ps(launcher, "-Script", script, home=home)
    assert p.returncode == 1 and not (tmp_path / "ran.txt").exists()
    assert "was not started" in launcher.with_name("start.log").read_text(encoding="utf-8")
