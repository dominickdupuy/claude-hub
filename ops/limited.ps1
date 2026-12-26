<#
.SYNOPSIS
  Start a program without administrator rights from a process that has them. Dot-source it.

.DESCRIPTION
  A task that runs "whether the user is signed in or not" (S4U) gets an administrator's full token,
  also with RunLevel Limited, and so does everything it starts. Claude sessions must not run like
  that. Invoke-HubLimited starts a program with the token Windows gives the same user's normal
  windows: Administrators only as a deny entry, the administrator privileges removed, medium
  integrity. It waits, and returns the exit code. The program gets no console window and no
  standard output: it has to write its own log.
#>
$HubLimitedSource = @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;

public static class HubLimited
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct STARTUPINFO {
        public int cb; public string reserved, desktop, title;
        public int x, y, xSize, ySize, xChars, yChars, fill, flags;
        public short show, reserved2; public IntPtr reserved3, stdIn, stdOut, stdErr;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_INFORMATION { public IntPtr process, thread; public int pid, tid; }
    [StructLayout(LayoutKind.Sequential)]
    struct SID_AND_ATTRIBUTES { public IntPtr sid; public uint attributes; }

    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", SetLastError = true)] static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool GetExitCodeProcess(IntPtr h, out uint code);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool OpenProcessToken(IntPtr p, uint access, out IntPtr token);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool CreateRestrictedToken(IntPtr token, uint flags,
        uint disableCount, IntPtr disable, uint deleteCount, IntPtr delete, uint restrictCount, IntPtr restrict, out IntPtr result);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool SetTokenInformation(IntPtr token, int cls, IntPtr info, int length);
    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern bool CreateProcessAsUserW(IntPtr token,
        string app, StringBuilder line, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd,
        ref STARTUPINFO si, out PROCESS_INFORMATION pi);

    static void Check(bool ok, string what) {
        if (!ok) { int e = Marshal.GetLastWin32Error(); throw new Win32Exception(e, what + ": " + new Win32Exception(e).Message); }
    }

    static IntPtr Copy(byte[] b) { IntPtr p = Marshal.AllocHGlobal(b.Length); Marshal.Copy(b, 0, p, b.Length); return p; }

    static IntPtr Sid(SecurityIdentifier s) { byte[] b = new byte[s.BinaryLength]; s.GetBinaryForm(b, 0); return Copy(b); }

    static void Set(IntPtr token, int cls, IntPtr info, int length, string what) {
        Check(SetTokenInformation(token, cls, info, length), what);
    }

    static IntPtr Token() {
        IntPtr mine, low;
        Check(OpenProcessToken(GetCurrentProcess(), 0x0002 | 0x0001 | 0x0008 | 0x0080, out mine), "OpenProcessToken");
        try { Check(CreateRestrictedToken(mine, 0x4 /* LUA_TOKEN */, 0, IntPtr.Zero, 0, IntPtr.Zero, 0, IntPtr.Zero, out low), "CreateRestrictedToken"); }
        finally { CloseHandle(mine); }
        SecurityIdentifier me = WindowsIdentity.GetCurrent().User;
        // New objects belong to the user, who can open them (the elevated default is Administrators).
        IntPtr owner = Marshal.AllocHGlobal(IntPtr.Size);
        Marshal.WriteIntPtr(owner, Sid(me));
        Set(low, 4 /* TokenOwner */, owner, IntPtr.Size, "TokenOwner");
        RawAcl acl = new RawAcl(2, 2);
        const int all = 0x10000000;      // GENERIC_ALL
        acl.InsertAce(0, new CommonAce(AceFlags.None, AceQualifier.AccessAllowed, all, me, false, null));
        acl.InsertAce(1, new CommonAce(AceFlags.None, AceQualifier.AccessAllowed, all, new SecurityIdentifier("S-1-5-18"), false, null));
        byte[] raw = new byte[acl.BinaryLength]; acl.GetBinaryForm(raw, 0);
        IntPtr dacl = Marshal.AllocHGlobal(IntPtr.Size);
        Marshal.WriteIntPtr(dacl, Copy(raw));
        Set(low, 6 /* TokenDefaultDacl */, dacl, IntPtr.Size, "TokenDefaultDacl");
        SID_AND_ATTRIBUTES label = new SID_AND_ATTRIBUTES();
        label.sid = Sid(new SecurityIdentifier("S-1-16-8192")); label.attributes = 0x20;      // medium integrity
        IntPtr p = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(SID_AND_ATTRIBUTES)));
        Marshal.StructureToPtr(label, p, false);
        Set(low, 25 /* TokenIntegrityLevel */, p, Marshal.SizeOf(typeof(SID_AND_ATTRIBUTES)), "TokenIntegrityLevel");
        return low;
    }

    public static int Run(string app, string arguments, string cwd) {
        IntPtr token = Token();
        PROCESS_INFORMATION pi;
        try {
            STARTUPINFO si = new STARTUPINFO(); si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
            StringBuilder line = new StringBuilder("\"" + app + "\" " + arguments, 32768);
            Check(CreateProcessAsUserW(token, app, line, IntPtr.Zero, IntPtr.Zero, false, 0x08000000 /* no window */,
                IntPtr.Zero, cwd, ref si, out pi), "CreateProcessAsUser");
        } finally { CloseHandle(token); }
        CloseHandle(pi.thread);
        try {
            WaitForSingleObject(pi.process, 0xFFFFFFFF);
            uint code; Check(GetExitCodeProcess(pi.process, out code), "GetExitCodeProcess");
            return unchecked((int)code);
        } finally { CloseHandle(pi.process); }
    }

    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool GetTokenInformation(IntPtr token, int cls, IntPtr info, int length, out int needed);

    // The integrity level of a running process: 0x2000 medium (a normal window), 0x3000 high (administrator).
    public static int Level(int pid) {
        IntPtr p = OpenProcess(0x1000, false, pid), t = IntPtr.Zero;
        Check(p != IntPtr.Zero, "OpenProcess");
        try {
            Check(OpenProcessToken(p, 0x0008, out t), "OpenProcessToken");
            IntPtr b = Marshal.AllocHGlobal(256); int n;
            Check(GetTokenInformation(t, 25, b, 256, out n), "GetTokenInformation");
            string[] parts = new SecurityIdentifier(Marshal.ReadIntPtr(b)).Value.Split('-');
            return int.Parse(parts[parts.Length - 1]);
        } finally { if (t != IntPtr.Zero) CloseHandle(t); CloseHandle(p); }
    }
}
'@

function Invoke-HubLimited([string]$Program, [string]$Arguments, [string]$Directory) {
    if (-not ('HubLimited' -as [type])) { Add-Type -TypeDefinition $HubLimitedSource }
    return [HubLimited]::Run($Program, $Arguments, $Directory)
}

function Restart-HubLimited([string]$Script, $Bound, [string]$Directory) {
    # Run a script again with the same parameters, plus -Unelevated, and without administrator rights.
    $more = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $Script + '" -Unelevated'
    foreach ($k in $Bound.Keys) {
        $v = $Bound[$k]
        if ($v -is [switch]) { if ($v) { $more += " -$k" } }
        elseif ("$v") { $more += " -$k `"$(@($v) -join ',')`"" }
    }
    return Invoke-HubLimited (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') $more $Directory
}

function Get-HubProcessLevel([int]$Id) {
    if (-not ('HubLimited' -as [type])) { Add-Type -TypeDefinition $HubLimitedSource }
    return [HubLimited]::Level($Id)
}
