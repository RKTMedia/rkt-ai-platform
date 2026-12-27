"""Default local, read-only diagnostics shared by client and server agents."""
import base64
import os
import re
import sys
from pathlib import Path

# These commands run without operator-supplied arguments, profiles or user modules.
PS_INVENTORY = frozenset('''
Get-Process Get-Service Get-ScheduledTask Get-ComputerInfo Get-HotFix Get-Uptime
Get-Disk Get-Partition Get-Volume Get-PhysicalDisk Get-StoragePool Get-VirtualDisk
Get-StorageJob Get-StorageSubsystem Get-NetIPAddress Get-NetAdapter Get-NetIPConfiguration
Get-NetRoute Get-NetTCPConnection Get-NetUDPEndpoint Get-NetNeighbor Get-NetAdapterStatistics
Get-NetAdapterAdvancedProperty Get-NetIPInterface Get-NetConnectionProfile Get-DnsClient
Get-DnsClientServerAddress Get-DnsClientGlobalSetting Get-NetFirewallProfile Get-NetFirewallRule
Get-NetFirewallPortFilter Get-NetFirewallAddressFilter Get-NetFirewallApplicationFilter
Get-NetFirewallServiceFilter Get-LocalUser Get-LocalGroup Get-Culture Get-TimeZone Get-Random
Get-VM Get-VMHost Get-VMSwitch Get-SmbShare Get-SmbConnection Get-SmbServerConfiguration
Get-SmbClientConfiguration Get-Printer Get-PrinterDriver Get-Website Get-WebApplication
Get-WebBinding Get-VMNetworkAdapter Get-DnsServerZone Get-DhcpServerv4Scope
'''.lower().split())
CIM_CLASSES = frozenset('''
Win32_OperatingSystem Win32_ComputerSystem Win32_Processor Win32_LogicalDisk
Win32_DiskDrive Win32_PhysicalMemory Win32_VideoController Win32_NetworkAdapter
Win32_Service Win32_BIOS
'''.lower().split())

SYSTEM = {tuple(line.lower().split()) for line in '''
hostname
whoami
systeminfo
tasklist
ipconfig
ipconfig /all
ipconfig /displaydns
netstat
netstat -ano
arp -a
route print
driverquery
qwinsta
quser
query session
query user
sc.exe query
sc.exe queryex
schtasks /query
gpresult /r
gpresult /v
fsutil fsinfo drives
net user
net localgroup
net share
net use
net statistics workstation
net statistics server
netsh interface show interface
netsh interface ip show config
netsh advfirewall show allprofiles
w32tm /query /status
w32tm /query /configuration
w32tm /query /peers
wevtutil el
powercfg /list
powercfg /query
dism /online /Get-Features
dism /online /Get-Packages
dism /online /Get-Drivers
'''.strip().splitlines()}


def diagnostic_invocation(command):
    """Return a structured invocation, or None without ever running unknown input."""
    if os.name!='nt' or not re.fullmatch(r'[A-Za-z0-9._/ -]+', command):
        return None
    words=tuple(command.lower().split())
    if not words:
        return None
    win=Path(os.environ['SystemRoot'])
    system=win/'System32'
    if words in SYSTEM:
        name, *args=words
        path=system/(name if name.endswith('.exe') else name+'.exe')
        return ([str(path),*args],{}) if path.is_file() else None
    if words in (('ping','127.0.0.1'),('ping','localhost'),('tracert','127.0.0.1')):
        return [str(system/(words[0]+'.exe')),words[1]],{}
    if words==('python','--version'):
        return [sys.executable,'--version'],{}
    if words==('pip','--version'):
        return [sys.executable,'-I','-m','pip','--version'],{}
    fixed_apps={
        'git':('Git/bin/git.exe',('--version',)),
        'node':('nodejs/node.exe',('--version',)),
        'dotnet':('dotnet/dotnet.exe',('--info','--version','--list-sdks','--list-runtimes')),
        'docker':('Docker/Docker/resources/bin/docker.exe',('--version',)),
        'nvidia-smi':('NVIDIA Corporation/NVSMI/nvidia-smi.exe',()),
    }
    if words[0] in fixed_apps:
        filename,options=fixed_apps[words[0]]
        args=words[1:]
        if not (len(args)==1 and args[0] in options or not args and not options):
            return None
        path=Path(os.environ['ProgramFiles'])/filename
        if words[0]=='nvidia-smi' and not path.is_file():
            path=system/'nvidia-smi.exe'
        return ([str(path),*args],{}) if path.is_file() else None
    if len(words)==1 and words[0] in PS_INVENTORY:
        script=words[0]
    elif len(words) in (2,3) and words[0] in ('get-ciminstance','get-wmiobject') and words[-1] in CIM_CLASSES:
        if len(words)==3 and words[1] not in ('-classname','-class'):
            return None
        script=f'{words[0]} {words[-1]}'
    elif len(words)==2 and words[0]=='start-sleep' and words[1].isdigit() and int(words[1])<=20:
        script=f'Start-Sleep -Seconds {int(words[1])}'
    elif len(words)==3 and (words[0],words[1]) in (('get-process','-name'),('get-service','-name'),('get-scheduledtaskinfo','-taskname')) and re.fullmatch(r'[a-z0-9_.-]{1,48}',words[2]):
        script=f"{words[0]} {words[1]} '{words[2]}'"
    elif len(words)==4 and words[0]=='test-netconnection' and words[1] in ('localhost','127.0.0.1') and words[2]=='-port' and words[3].isdigit() and 1<=int(words[3])<=65535:
        script=f"Test-NetConnection {words[1]} -Port {int(words[3])}"
    else:
        return None
    powershell=system/'WindowsPowerShell/v1.0'
    prefix="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $ErrorActionPreference='Stop'; "
    encoded=base64.b64encode((prefix+script).encode('utf-16-le')).decode('ascii')
    return [str(powershell/'powershell.exe'),'-NoProfile','-NonInteractive','-EncodedCommand',encoded],{
        'PSModulePath':str(powershell/'Modules'),
        'PATH':os.pathsep.join(map(str,(system,win,powershell))),
    }
