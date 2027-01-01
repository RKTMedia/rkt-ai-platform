# Fixed client-side credential bridge. Input JSON contains a credential reference, not its contents.
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$env:PSModulePath=Join-Path $PSHOME 'Modules'
try {
    $req=([Console]::In.ReadToEnd() | ConvertFrom-Json)
    $opts=@{ComputerName=[string]$req.host;Port=[int]$req.port;ErrorAction='Stop'}
    if($req.ssl){$opts.UseSSL=$true}
    switch($req.auth){
        'winrm_current' {}
        'winrm_clixml' {
            $cred=Import-Clixml -LiteralPath ([string]$req.credential)
            if($cred -isnot [System.Management.Automation.PSCredential]){throw 'Invalid local credential type'}
            $opts.Credential=$cred
        }
        'winrm_json' {
            $obj=Get-Content -LiteralPath ([string]$req.credential) -Raw | ConvertFrom-Json
            if(-not $obj.username -or -not $obj.password){throw 'Expected username/password in local credential JSON'}
            $secure=ConvertTo-SecureString ([string]$obj.password) -AsPlainText -Force
            $opts.Credential=[System.Management.Automation.PSCredential]::new([string]$obj.username,$secure)
            Remove-Variable obj,secure -ErrorAction SilentlyContinue
        }
        default {throw 'Unsupported local auth type'}
    }
    if($req.via){
        if(-not $opts.Credential){throw 'WinRM hop requires an explicit credential'}
        $hop=@{
            ComputerName=[string]$req.via
            Credential=$opts.Credential
            Authentication='Negotiate'
            SessionOption=(New-PSSessionOption -OpenTimeout 6000)
            ErrorAction='Stop'
            ArgumentList=@($opts.ComputerName,$opts.Port,[bool]$opts.UseSSL,$opts.Credential,[string]$req.command,[int]$req.seconds)
        }
        Invoke-Command @hop -ScriptBlock {
            param($TargetName,[int]$TargetPort,[bool]$Tls,[pscredential]$TargetCredential,[string]$Command,[int]$Seconds)
            $target=@{
                ComputerName=$TargetName
                Port=$TargetPort
                UseSSL=$Tls
                Credential=$TargetCredential
                Authentication='Negotiate'
                SessionOption=(New-PSSessionOption -OpenTimeout 6000)
                ScriptBlock=[scriptblock]::Create($Command)
                AsJob=$true
                ErrorAction='Stop'
            }
            $job=Invoke-Command @target
            try {
                if(-not (Wait-Job -Job $job -Timeout $Seconds)){throw 'WinRM target command timed out'}
                Receive-Job -Job $job -ErrorAction Stop
            } finally {
                if($job.State -in ('Running','NotStarted','Blocked')){Stop-Job -Job $job -ErrorAction SilentlyContinue}
                Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
            }
        }
    } else {
        $opts.ScriptBlock=[scriptblock]::Create([string]$req.command)
        Invoke-Command @opts
    }
} catch {
    # Never print the local credential object or input JSON.
    [Console]::Error.WriteLine(('WinRM failed: '+$_.Exception.Message));exit 1
}
