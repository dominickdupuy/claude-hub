# Install on another PC over SSH

For a Windows PC you reach with SSH as an administrator, where the hub should start with the PC
whoever is signed in. Run from the PC you sit at (the laptop). It uses the careful preset, no Duet
connection, port 8797 on 127.0.0.1 and Tailscale https port 8443. The hub goes to
`services\claude-hub` and its data to `.claude-hub`, both in the user's home, with one scheduled
task, `ClaudeHub`. `hubpc` below is the PC's SSH name.

The PC needs Windows 10 or 11, Python 3.12 or newer, Tailscale, and Claude Code (its own
`claude.exe`) installed and signed in.

An administrator's SSH window is elevated. The hub's setup refuses such a window, because everything
it starts would be administrator too. These scripts run it in the background as the same user
without those rights (`ops/limited.ps1`), and the hub itself runs that way too: its task begins with
`C:\Program Files\ClaudeHub\start.ps1`, which ordinary programs can't change and which gives the rights
up before anything from your home folder runs. `install.ps1` writes that file, `verify.ps1` checks who
can change it, `remove.ps1` takes it away.
Never run `claude --bg` or `claude agents` in that window: Claude's background service would keep
administrator rights.

## 1. Copy

In a clone of this repository, on the branch to install:

    git archive --format=zip --prefix=claude-hub-src/ -o ../claude-hub-src.zip HEAD
    scp ../claude-hub-src.zip hubpc:
    ssh hubpc "if (Test-Path claude-hub-src) { Remove-Item -Recurse -Force claude-hub-src }; Expand-Archive -Force claude-hub-src.zip ."

(That is for a PC whose SSH shell is PowerShell. With cmd, put `powershell -Command` in front.)
Every script below runs like this:

    ssh hubpc "powershell -NoProfile -ExecutionPolicy Bypass -File claude-hub-src/ops/over-ssh/check.ps1"

## 2. `check.ps1`

Changes nothing that stays. It ends with `READY`, or lists what is missing. Look also at its lines
on sleep and on Tailscale "with nobody signed in" (`tailscale set --unattended=true`): both can make
the hub unreachable at times. If another program has https port 8443, that is `MISSING`: the hub
would have no address.

## 3. `install.ps1`

Safe to run again; also the way to update (repeat step 1 first). It takes some minutes (Python
packages, and a 47 MB search extension at the first start) and ends with `INSTALLED` and the
address. What Tailscale served before must still be in the list it prints.

An update keeps the hub's data: the passcode, the keys of your other PCs, jobs and devices. It keeps
the version from before too (see "Go back"). A hub that was installed to start when you sign in starts
with the PC from then on.

While jobs run, an update changes nothing and says so; `install.ps1 -Force` updates anyway (the jobs
go on). It gives the hub up to 90 seconds to close. If a step fails after that, it starts the hub
again and says whether it runs.

## 4. The passcode

Whoever will use the hub types it, in their own terminal window. 8 or more characters, not only
digits. Until then nobody can sign in, from anywhere.

    ssh -t hubpc "cmd /c claude-hub-src\ops\over-ssh\passcode.cmd"

## 5. The laptop's sessions

On the laptop, in the clone. The key goes through the pipe and is never shown.

    ssh hubpc "powershell -NoProfile -ExecutionPolicy Bypass -File claude-hub-src/ops/over-ssh/add-pc.ps1 laptop" | python hooks/remote.py install --url https://ADDRESS:8443 --name laptop --key-stdin
    python hooks/remote.py status

What it sends is in [docs/PHONE.md](../../docs/PHONE.md). Sessions opened after this show up.

## 6. `verify.ps1`

Kills the hub once to see it come back, and runs one small Claude job to its end (`-NoJob` leaves that
out). It ends with `ALL CHECKS PASSED`. Only a restart of the PC really tests "starts with the PC".

It looks at the rights of the hub, of that job, and of Claude's background service if it runs. It
also says how the job ran. The first time that is `headless`, because Claude does not trust the test
folder `claude-work` yet; live jobs, which use the background service, are then not tested. To test
one, open plain `claude` in `claude-work` once on that PC, accept the question about trust, close it,
and run `verify.ps1` again.

## Go back

    ssh hubpc "powershell -NoProfile -ExecutionPolicy Bypass -File claude-hub-src/ops/over-ssh/undo.ps1"

Puts back the version from before the last update, with the scheduled task it had, and ends with
`UNDONE`. The hub's data stays as it is now. The kept version is in `C:\Program Files\ClaudeHub\before`,
where only an administrator can change it.

## Remove

    ssh hubpc "powershell -NoProfile -ExecutionPolicy Bypass -File claude-hub-src/ops/over-ssh/remove.ps1"
    python hooks/remote.py uninstall

`-Purge` on the first line deletes the hub's data too. Claude Code's own transcripts always stay.
The program folder stays; delete it by hand.

## Tested

`.github/workflows/windows.yml` runs these scripts on a fresh Windows with stand-ins for Claude Code
and Tailscale, also an update while a job runs, one that fails, one over a task without `start.ps1`,
a line added to the hub's files (it must not run as administrator), a taken port 8443 and an elevated
background service (`.github/over-ssh/cases.ps1`). The test suite is in `hub-tests.yml` and `guard-tests.yml`. The account there is an
administrator, so the suite is started without those rights (`ops/limited.ps1`), as the hub is
meant to run. Another part does it as an ordinary administrator with UAC on (`ordinary-admin.ps1`): a new
install, and an update of an older version, the way back, and the update again
(`old-version.ps1`).
