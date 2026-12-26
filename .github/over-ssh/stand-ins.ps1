# CI only. claude.exe answers --version, auth status and agents. A headless job (-p) and a session of the
# background service just stay for 10 minutes. `--bg` refuses the folder as not trusted, or, with live.txt
# next to it, starts such a service with one session. With answer.txt next to it, -p does what the real one
# did with a one-word job: it writes its answer, only its SessionEnd hook reaches the hub, and then it closes. With slow.txt next to it, `agents` takes a minute,
# which keeps the hub busy. tailscale.exe serves one address (443, another app's) and one on 8443 when
# served.txt next to it names a target. Neither does anything else.
$ErrorActionPreference = 'Stop'
$claude = @'
using System; using System.Diagnostics; using System.IO; using System.Threading;
class P {
  static string dir = AppDomain.CurrentDomain.BaseDirectory, self = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "claude.exe");
  static Process Run(string arguments, bool shell) {
    ProcessStartInfo i = new ProcessStartInfo(self, arguments);
    i.UseShellExecute = shell; i.CreateNoWindow = true; i.WindowStyle = ProcessWindowStyle.Hidden;
    return Process.Start(i); }
  static string Line(string type, string message) {
    return "{\"type\": \"" + type + "\", \"isSidechain\": false, \"timestamp\": \"" + DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ") + "\", \"message\": " + message + "}\n"; }
  static int Answer(string[] a) {
    string id = a[Array.IndexOf(a, "--session-id") + 1], home = Environment.GetEnvironmentVariable("USERPROFILE");
    string to = Path.Combine(home, ".claude", "projects", "ci"), hub = Path.Combine(home, "services", "claude-hub");
    Directory.CreateDirectory(to); Thread.Sleep(1500);
    File.WriteAllText(Path.Combine(to, id + ".jsonl"), Line("user", "{\"role\": \"user\", \"content\": \"Say OK\"}")
      + Line("assistant", "{\"role\": \"assistant\", \"stop_reason\": \"end_turn\", \"content\": [{\"type\": \"text\", \"text\": \"OK\"}]}"));
    ProcessStartInfo i = new ProcessStartInfo(Path.Combine(hub, ".venv", "Scripts", "pythonw.exe"), "\"" + Path.Combine(hub, "hooks", "forward.py") + "\" --hub-hook");
    i.UseShellExecute = false; i.RedirectStandardInput = true;
    using (Process h = Process.Start(i)) {
      h.StandardInput.Write("{\"hook_event_name\": \"SessionEnd\", \"session_id\": \"" + id + "\", \"reason\": \"other\"}");
      h.StandardInput.Close(); h.WaitForExit(); }
    Thread.Sleep(2000); Console.WriteLine("OK"); return 0; }
  static int Main(string[] a) {
    string c = a.Length > 0 ? a[0] : "";
    if (c == "--version") Console.WriteLine("2.1.400 (Claude Code)");
    if (c == "auth") Console.WriteLine("{\"loggedIn\": true, \"authMethod\": \"claude.ai\", \"email\": \"ci-user@example.com\"}");
    if (c == "agents") { if (File.Exists(Path.Combine(dir, "slow.txt"))) Thread.Sleep(60000); Console.WriteLine("[]"); }
    if (c == "-p" && File.Exists(Path.Combine(dir, "answer.txt"))) return Answer(a);
    if (c == "-p" || c == "--bg-pty-host") Thread.Sleep(600000);
    if (c == "--bg") {
      if (!File.Exists(Path.Combine(dir, "live.txt"))) { Console.Error.WriteLine("Workspace not trusted"); return 1; }
      string id = Guid.NewGuid().ToString();
      Run("daemon run --origin transient " + id, true);      // (through the shell: it must not hold our output open)
      Console.WriteLine("backgrounded - " + id.Substring(0, 8)); }
    if (c == "daemon") {
      string id = a.Length > 4 ? a[4] : Guid.NewGuid().ToString();
      Process s = Run("--bg-pty-host", false);
      string home = Environment.GetEnvironmentVariable("USERPROFILE"), to = Path.Combine(home, ".claude", "sessions");
      Directory.CreateDirectory(to);
      File.WriteAllText(Path.Combine(to, s.Id + ".json"), "{\"pid\": " + s.Id + ", \"sessionId\": \"" + id + "\", \"jobId\": \"" + id.Substring(0, 8)
        + "\", \"kind\": \"bg\", \"status\": \"busy\", \"cwd\": \"" + Path.Combine(home, "claude-work").Replace("\\", "\\\\") + "\"}");
      s.WaitForExit(); }
    return 0; } }
'@
$tailscale = @'
using System; using System.IO;
class Q { static int Main(string[] a) {
  string f = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "served.txt");
  bool on = File.Exists(f); string c = string.Join(" ", a); string to = on ? File.ReadAllText(f).Trim() : "";
  string w1 = "\"pc.example.ts.net:443\":{\"Handlers\":{\"/\":{\"Proxy\":\"http://127.0.0.1:3000\"}}}";
  string w2 = "\"pc.example.ts.net:8443\":{\"Handlers\":{\"/\":{\"Proxy\":\"" + to + "\"}}}";
  if (c == "status --json") Console.WriteLine("{\"Self\":{\"DNSName\":\"pc.example.ts.net.\"}}");
  else if (c == "debug prefs") Console.WriteLine("{\"ForceDaemon\": true}");
  else if (c == "serve status --json") Console.WriteLine("{\"TCP\":{\"443\":{\"HTTPS\":true}" + (on ? ",\"8443\":{\"HTTPS\":true}" : "") + "},\"Web\":{" + w1 + (on ? "," + w2 : "") + "}}");
  else if (c == "serve status") { Console.WriteLine("https://pc.example.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:3000");
    if (on) Console.WriteLine("\nhttps://pc.example.ts.net:8443 (tailnet only)\n|-- / proxy " + to); }
  else if (c == "funnel status") Console.WriteLine("No serve config");
  else if (c.Contains("--https=8443") && c.EndsWith("off")) File.Delete(f);
  else if (c.Contains("--https=8443")) File.WriteAllText(f, a[a.Length - 1]);
  else { Console.Error.WriteLine("stand-in: unexpected " + c); return 1; }
  return 0; } }
'@
$bin = Join-Path $HOME '.local\bin'
New-Item -ItemType Directory -Force $bin, (Join-Path $HOME '.claude\projects') | Out-Null
Add-Type -TypeDefinition $claude -OutputAssembly (Join-Path $bin 'claude.exe') -OutputType ConsoleApplication
$ts = 'C:\Program Files\Tailscale'
New-Item -ItemType Directory -Force $ts | Out-Null
Add-Type -TypeDefinition $tailscale -OutputAssembly (Join-Path $ts 'tailscale.exe') -OutputType ConsoleApplication
& (Join-Path $bin 'claude.exe') --version
& (Join-Path $ts 'tailscale.exe') serve status
