# Notifications, the iPhone widget and your other PCs

All three are optional and off until you set them up on the app's **Phone** page (Alerts, then
Phone). They need the hub's Tailscale address (`ops\tailscale-serve.ps1`).

None of this has run on a real iPhone, with Apple's push service or in the Scriptable app yet. It was
written from their documentation and tested with stand-ins, so try each part once before you rely on it.

## Notifications

1. On the phone, open the hub's address in Safari, then Share, **Add to Home Screen**. iOS allows
   notifications only for a web app opened from there (iOS 16.4 or later).
2. Open it from the Home Screen, sign in, go to Alerts, Phone, and tap **Turn on notifications**.
3. Tap **Send a test**.

What is sent, and when (`hub\push.py`):

| Kind | Examples | When |
|---|---|---|
| Needs you | a permission prompt, a question | when it has waited 45 seconds |
| Failed | a failed turn or job, an account at its usage limit | the same |
| Finished | a job, a turn of 5 minutes or more | at most every 15 minutes |

A session that only waits for its next prompt is not news. Several things at once arrive as one
notification, there are at least 2 minutes between two of them and at most 8 in an hour, and in the
quiet hours (22:30 to 07:30, PC time) nothing comes until one summary at the end. Nothing is lost
in between: what waited goes out with the next one, unless it was answered meanwhile. When the push
service fails, the hub tries again for up to a day.

**What leaves the PC.** The hub sends each notification to the push service of the browser's maker
(for an iPhone, Apple's). The text is encrypted for that one phone, so the service can't read it. It
sees that something was sent, when, and to which device. The text holds counts and kinds and the
PC's name ("1 permission prompt on my-pc"). Session titles are in it only if you switch that on:
the Lock Screen shows them to anyone. Prompts, replies, paths and commands are never in it.

iOS sometimes drops a web app's subscription without a word. The app checks at every start and says
so. A tap on a notification can also land on the page that was open last (a known iOS bug); the
Alerts tab has what it was about.

## The iPhone widget

iOS lets no web app draw a widget, so it is a script for the free app
[Scriptable](https://apps.apple.com/app/id1405459188). On the Phone page tap **Make the widget
script**, copy it into a new script in Scriptable and run it once within 10 minutes. Then add a
Scriptable widget and choose the script. It works on the Home Screen (all sizes) and the Lock Screen
(counts only).

- The script holds a pairing code that works once. Its first run trades the code for a key, which it
  keeps in the phone's Keychain. The key reads the widget's summary (`GET /api/widget`) and nothing
  else. **Disconnect** makes it useless.
- iOS decides how often a widget refreshes, usually every 15 to 60 minutes. For anything urgent use
  the notifications.
- Tailscale has to be on. Without it the widget shows the last numbers and when they are from; the two
  smallest Lock Screen shapes say "no connection" or "?".
- A tap opens the hub in Safari, not the Home Screen app, so sign in there once too.

## Sessions of your other PCs

The hub sees the sessions of its own PC. Another PC can report its sessions to it:

1. On the hub's PC: `.venv\Scripts\python.exe -m hub remote add laptop`. It prints a key, once.
2. On the other PC, with a copy of `hooks\remote.py` (one file, Python 3.9 or newer, nothing to
   install):

   ```powershell
   python remote.py install --url https://my-pc.example-tailnet.ts.net:8443 --name laptop
   ```

   It asks for the key, tries it, and adds one background hook to that PC's Claude settings, after a
   backup. `python remote.py uninstall` takes it out again. That a turn was stopped with Esc is
   reported only by Claude Code 2.1.335 or newer; an older one warns about an unknown hook at each start.

Those sessions then show with their state, in the app, the digest, the tools, the notifications and
the widget. They are **view only**: the hub can't answer, resume or close them. When such a session
has a page on claude.ai (Remote Control), its card opens that page. The other PC does not say when a
prompt there was approved, only that it came up and when the turn ended, so a prompt you approved
there can still reach the phone.

Sent for each event: the event, the session's id, the last part of its folder's name, the start of
the first prompt as a title (80 characters, without what looks like a key; `--no-titles` leaves it out), the kind of a prompt or an
error, and the claude.ai page. Never a transcript, a reply or a full path. The key can only report.
`python -m hub remote remove laptop` makes it useless.

Sessions that run in Anthropic's cloud (Claude Code on the web, tasks in Claude Duet) are not
shown. There is no supported way for a program on your PC to list them.

## A PC that several people use

**Put the hub only on a PC whose other accounts you trust.** All accounts share 127.0.0.1. While the
hub is not running (an update, a restart, the first seconds after the PC starts), a program of another
account can take its port. It then receives what your phone, your sessions and the `hub` command send
to the hub: the sign-in cookie, a passcode you type and the hub's own tokens. With those it can run
commands as you once the hub is back. A good passcode does not prevent this.

By default the hub starts when you sign in to Windows. To have it run from the moment the PC is on,
whoever signs in or nobody:

1. Install with `setup.ps1 -NoTasks -NoStart` in a normal window.
2. In an administrator window, in this folder:
   `.venv\Scripts\python.exe -m hub.setup tasks install --at-boot`, then
   `Start-ScheduledTask ClaudeHub`.

The hub still runs as you and not as administrator. Windows gives such a task of an administrator
full rights whatever its settings say, so the task first runs
`C:\Program Files\ClaudeHub\start.ps1`, which only an administrator can change. It gives the rights
up and only then starts `ops\start-hub.ps1` from your folder. If it can't, the hub does not start, and
`start.log` next to it says why. An install from before that file existed gets it by repeating step 2.

Windows lets only an administrator window change such a task, so before
you uninstall, run `... -m hub.setup tasks uninstall` in one. To do all of this over SSH, see
[ops/over-ssh](../ops/over-ssh/README.md).
Tailscale has to run unattended too (`tailscale set --unattended=true`), or the phone can't reach
the PC while nobody is signed in.

Other people with an account on the PC can also open `http://127.0.0.1:8787` and will see the
sign-in page, so choose a passcode they can't guess.
