# CTRL Toolkit — Detection & Defense

> IOCs, YARA rules, Sigma rules, and mitigations for CTRL toolkit.

---

## 🔍 Indicators of Compromise (IOCs)

### File Artifacts

| Path | Description | Hash/Pattern |
|------|-------------|--------------|
| `C:\Temp\keylog.txt` | Keylogger output file | Contains `[STEALUSER PIN CAPTURED]` |
| `C:\Temp\ctrl.exe` | CTRL management platform | .NET or Python executable |
| `C:\Temp\ligolo_agent.exe` | ligolo-ng agent | Go binary or Python wrapper |
| `C:\Temp\credential_phish.exe` | PIN phishing UI | Python/tkinter app |
| `C:\Temp\keylogger.dll` | Keylogger service | Python script |
| `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\*` | Wiped by dropper | All files deleted |

### Named Pipes

- `\\.\pipe\ctrl_management` — C2 communication pipe (victim-local only)

### Network IOCs

| Protocol | Destination | Purpose |
|----------|-------------|---------|
| TCP | `hui228.ru:7000` | ligolo-ng C2 connection |
| TCP | `*:7000` | ligolo-ng default port |
| HTTPS/TLS | `*:7000` | TLS-wrapped ligolo tunnel |
| TCP | `*:3389` | RDP connections via tunnel |
| TCP | `*:5267` | Raw TCP reverse shell |

### Registry Keys

```
HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList\BackdoorAdmin = 0
HKLM\System\CurrentControlSet\Control\Terminal Server\fDenyTSConnections = 0
HKLM\System\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp\UserAuthentication = 0
```

### Scheduled Tasks

- **Task Name**: `SystemMaintenanceTask`
- **Description**: "Performs routine system maintenance and diagnostics"
- **Action**: Launches ligolo_agent.exe + ctrl.exe via PowerShell
- **Trigger**: At logon + every 30 minutes
- **Run As**: SYSTEM with highest privileges

### Local Users

- **Username**: `BackdoorAdmin` (or similar)
- **Full Name**: "System Administrator"
- **Description**: "System Maintenance Account"
- **Group Membership**: Administrators
- **Properties**: Hidden from login screen

### Firewall Rules

- **Rule Name**: "Remote Desktop" — Allow TCP/3389 inbound
- **Rule Name**: "System Diagnostics" — Allow TCP/5267 inbound
- **Rule Name**: "System Updates" — Allow TCP/7000 outbound

---

## 🎯 YARA Rules

### Rule 1: LNK Dropper Detection

```yara
rule CTRL_LNK_Dropper
{
    meta:
        description = "Detects CTRL toolkit LNK dropper"
        author = "AtF Framework"
        date = "2026-03-30"
        reference = "Censys CTRL analysis"
        severity = "high"
    
    strings:
        // LNK header
        $lnk_header = { 4C 00 00 00 01 14 02 00 }
        
        // PowerShell execution
        $ps_exec = "powershell.exe" nocase wide ascii
        $ps_hidden = "-WindowStyle Hidden" nocase wide ascii
        $ps_bypass = "-ExecutionPolicy Bypass" nocase wide ascii
        
        // Startup folder wipe
        $startup_wipe = "Remove-Item" nocase wide ascii
        $startup_path = "Start Menu\\Programs\\Startup" nocase wide ascii
        
        // Base64 stager execution
        $b64_decode = "FromBase64String" nocase wide ascii
        $iex = "IEX" nocase wide ascii
        
    condition:
        $lnk_header at 0 and
        $ps_exec and
        ($ps_hidden or $ps_bypass) and
        ($startup_wipe or $b64_decode)
}
```

### Rule 2: PowerShell Stager Detection

```yara
rule CTRL_PowerShell_Stager
{
    meta:
        description = "Detects CTRL PowerShell stager"
        author = "AtF Framework"
        severity = "critical"
    
    strings:
        // Connectivity test
        $tcp_test = "System.Net.Sockets.TcpClient" nocase
        
        // Payload download
        $webclient = "System.Net.WebClient" nocase
        $download = "DownloadFile" nocase
        
        // Backdoor user creation
        $newuser = "New-LocalUser" nocase
        $addgroup = "Add-LocalGroupMember" nocase
        $admins = "Administrators" nocase
        
        // Scheduled task persistence
        $schtask_new = "New-ScheduledTask" nocase
        $schtask_reg = "Register-ScheduledTask" nocase
        $task_name = "SystemMaintenanceTask" nocase
        
        // Firewall rules
        $firewall = "netsh advfirewall firewall" nocase
        
        // ligolo-ng agent launch
        $ligolo = "ligolo" nocase
        $ignore_cert = "-ignore-cert" nocase
        
    condition:
        4 of them
}
```

### Rule 3: CTRL Management Platform

```yara
rule CTRL_Management_Platform
{
    meta:
        description = "Detects CTRL management platform (ctrl.exe)"
        author = "AtF Framework"
        severity = "high"
    
    strings:
        // Named pipe
        $pipe_name = "\\\\.\\pipe\\ctrl_management" ascii wide
        
        // Commands
        $cmd_sysinfo = "sysinfo" ascii wide
        $cmd_phish = "phish" ascii wide
        $cmd_keylog = "keylog" ascii wide
        $cmd_toast = "toast" ascii wide
        
        // Log signature
        $log_prefix = "[STEALUSER PIN CAPTURED]" ascii wide
        $log_file = "C:\\Temp\\keylog.txt" ascii wide nocase
        
        // Python imports (if Python-based)
        $py_namedpipe = "win32pipe" ascii
        $py_json = "import json" ascii
        
    condition:
        $pipe_name and 2 of ($cmd_*) and
        ($log_prefix or $log_file or any of ($py_*))
}
```

### Rule 4: Credential Phishing UI

```yara
rule CTRL_Credential_Phish
{
    meta:
        description = "Detects CTRL Windows Hello phishing UI"
        author = "AtF Framework"
        severity = "high"
    
    strings:
        // UI elements
        $ui_title = "Windows Security" wide ascii
        $ui_pin_prompt = "Enter your PIN" wide ascii nocase
        $ui_signin = "Sign in" wide ascii
        
        // Keyboard blocking
        $block_alttab = "Alt-Tab" ascii wide
        $block_altf4 = "Alt-F4" ascii wide
        $block_winkey = "Super_" ascii
        
        // tkinter (Python UI)
        $tkinter = "import tkinter" ascii
        $topmost = "topmost" ascii
        $protocol_wm = "WM_DELETE_WINDOW" ascii
        
        // Log capture
        $captured_log = "[STEALUSER PIN CAPTURED]" ascii wide
        
    condition:
        2 of ($ui_*) and
        2 of ($block_*) and
        ($captured_log or any of ($tkinter, $topmost, $protocol_wm))
}
```

### Rule 5: ligolo-ng Agent

```yara
rule CTRL_Ligolo_Agent
{
    meta:
        description = "Detects ligolo-ng agent used by CTRL"
        author = "AtF Framework"
        severity = "medium"
    
    strings:
        // ligolo-ng strings
        $ligolo_str1 = "ligolo" ascii nocase
        $ligolo_str2 = "-connect" ascii
        $ligolo_str3 = "-ignore-cert" ascii
        $ligolo_str4 = "-retry" ascii
        
        // Go binary markers
        $go_runtime = "runtime." ascii
        $go_main = "main." ascii
        
        // TLS/crypto
        $tls = "crypto/tls" ascii
        $x509 = "crypto/x509" ascii
        
    condition:
        2 of ($ligolo_*) and
        (any of ($go_*) or any of ($tls, $x509))
}
```

---

## 🛡️ Sigma Rules

### Sigma Rule 1: LNK Dropper Execution

```yaml
title: CTRL LNK Dropper Execution
id: a1b2c3d4-5678-90ab-cdef-1234567890ab
status: experimental
description: Detects execution of CTRL LNK dropper based on hidden PowerShell with Base64 stager
author: AtF Framework
date: 2026/03/30
references:
    - https://censys.io/
logsource:
    category: process_creation
    product: windows
detection:
    selection:
        Image|endswith: '\powershell.exe'
        CommandLine|contains|all:
            - '-WindowStyle Hidden'
            - '-ExecutionPolicy Bypass'
            - 'FromBase64String'
            - 'Remove-Item'
            - 'Startup'
    condition: selection
falsepositives:
    - Legitimate admin scripts
level: high
tags:
    - attack.execution
    - attack.t1059.001
    - attack.defense_evasion
    - attack.t1070.004
```

### Sigma Rule 2: Backdoor User Creation

```yaml
title: CTRL Backdoor User Creation
id: b2c3d4e5-6789-01bc-def0-2345678901bc
status: experimental
description: Detects creation of backdoor administrative user by CTRL stager
author: AtF Framework
date: 2026/03/30
logsource:
    product: windows
    service: security
detection:
    selection_event:
        EventID: 4720  # User account created
    selection_admin_add:
        EventID: 4732  # Member added to security-enabled local group
        TargetUserName: 'Administrators'
    selection_username:
        TargetUserName|contains:
            - 'Backdoor'
            - 'SystemAdmin'
            - 'Maintenance'
    condition: (selection_event and selection_username) or (selection_admin_add and selection_username)
falsepositives:
    - Legitimate admin account creation
level: high
tags:
    - attack.persistence
    - attack.t1136.001
```

### Sigma Rule 3: ligolo-ng Network Connection

```yaml
title: CTRL ligolo-ng C2 Connection
id: c3d4e5f6-789a-12cd-ef01-3456789012cd
status: experimental
description: Detects ligolo-ng agent connecting to C2 server
author: AtF Framework
date: 2026/03/30
logsource:
    category: network_connection
    product: windows
detection:
    selection:
        Image|endswith:
            - '\ligolo_agent.exe'
            - '\ligolo-agent.exe'
        Initiated: 'true'
        DestinationPort: 7000
    condition: selection
falsepositives:
    - Legitimate ligolo-ng usage (authorized red team ops)
level: high
tags:
    - attack.command_and_control
    - attack.t1090.001
```

### Sigma Rule 4: Named Pipe C2 Communication

```yaml
title: CTRL Named Pipe C2 Creation
id: d4e5f6a7-89ab-23de-f012-4567890123de
status: experimental
description: Detects creation of CTRL management named pipe
author: AtF Framework
date: 2026/03/30
logsource:
    product: windows
    category: pipe_created
detection:
    selection:
        PipeName: '\ctrl_management'
    condition: selection
falsepositives:
    - None expected
level: high
tags:
    - attack.command_and_control
    - attack.t1090
```

### Sigma Rule 5: Scheduled Task Persistence

```yaml
title: CTRL Scheduled Task Persistence
id: e5f6a7b8-9abc-34ef-0123-567890234ef0
status: experimental
description: Detects CTRL persistence via scheduled task
author: AtF Framework
date: 2026/03/30
logsource:
    product: windows
    service: security
detection:
    selection:
        EventID: 4698  # Scheduled task created
        TaskName|contains: 'Maintenance'
        TaskContent|contains|all:
            - 'ligolo'
            - 'ctrl.exe'
            - '-WindowStyle Hidden'
            - 'SYSTEM'
    condition: selection
falsepositives:
    - Legitimate system maintenance tasks
level: high
tags:
    - attack.persistence
    - attack.t1053.005
```

---

## 🚨 Detection Strategies

### 1. **Behavioral Detection**

Monitor for this sequence within 5 minutes:
1. LNK file execution → PowerShell (hidden)
2. PowerShell → Network connection (TCP/7000)
3. PowerShell → Local user creation
4. PowerShell → Scheduled task creation
5. PowerShell → Firewall rule modification
6. New process: ligolo_agent.exe or ligolo-agent.exe

### 2. **File Monitoring**

Monitor these paths for creation/modification:
- `C:\Temp\*.exe`, `C:\Temp\*.dll`, `C:\Temp\*.txt`
- `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\*` (deletion)

### 3. **Network Monitoring**

Alert on:
- Outbound connections to port 7000 (non-standard)
- TLS connections with self-signed certificates
- Persistent connections with long durations (>1 hour)
- RDP connections to internal hosts from unusual sources

### 4. **Process Monitoring**

Alert on:
- PowerShell with `-WindowStyle Hidden` + `-ExecutionPolicy Bypass`
- Processes creating named pipes with "ctrl" in name
- `schtasks.exe` creating tasks with SYSTEM privileges
- `net.exe` / `netsh.exe` modifying firewall rules
- Unknown binaries in `C:\Temp\`

---

## 🛠️ Mitigations

### Preventative Controls

1. **Application Whitelisting**
   - Block execution from `C:\Temp\`
   - Whitelist only approved executables

2. **PowerShell Hardening**
   - Enable Constrained Language Mode
   - Require code signing for scripts
   - Disable `-ExecutionPolicy Bypass`

3. **Network Segmentation**
   - Block outbound connections to port 7000
   - Restrict RDP to specific source IPs/networks

4. **Endpoint Protection**
   - Deploy EDR with behavioral detection
   - Enable tamper protection

### Detective Controls

1. **Enable Logging**
   - PowerShell script block logging
   - Process creation (Sysmon Event ID 1)
   - Network connections (Sysmon Event ID 3)
   - Named pipe creation (Sysmon Event ID 17-18)
   - Scheduled task creation (Event ID 4698)

2. **SIEM Rules**
   - Deploy Sigma rules above
   - Alert on multiple IOCs within short timeframe

3. **Threat Hunting**
   - Search for named pipes containing "ctrl"
   - Enumerate scheduled tasks with "Maintenance" or "System"
   - Check for hidden local users in registry
   - Review firewall rules for unauthorized changes

### Response Actions

1. **Immediate**
   - Isolate affected system from network
   - Kill processes: ligolo_agent.exe, ctrl.exe, powershell.exe
   - Disable scheduled task: `SystemMaintenanceTask`

2. **Remediation**
   - Delete files from `C:\Temp\`
   - Remove backdoor user accounts
   - Remove unauthorized scheduled tasks
   - Revert firewall rule changes
   - Delete named pipes
   - Clear `C:\Temp\keylog.txt`

3. **Investigation**
   - Collect memory dump
   - Extract PowerShell history
   - Review RDP logs for operator activity
   - Check for data exfiltration (keylog.txt contents)
   - Analyze network traffic for C2 communication

---

