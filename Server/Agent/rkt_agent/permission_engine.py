"""Operator-defined authority for tools that request an execution approval."""

import json
from fnmatch import fnmatchcase
import re
import time
import shlex
import secrets
from pathlib import PureWindowsPath
from pathlib import Path


DISPOSITIONS = {'allow', 'deny', 'delegate', 'ask'}
RULE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}')


def canonical_args(args):
    return json.dumps(args,ensure_ascii=False,sort_keys=True,allow_nan=False)


def validate_rules(rules):
    if not isinstance(rules, list) or len(rules) > 200:
        raise ValueError('Permission rules must be a list of at most 200 rules')
    names = set()
    for rule in rules:
        fields = {'id','effect','tool','category','profiles','resource','arguments','tools','categories','resources','resource_groups','argument_match','group_ids'}
        if not isinstance(rule, dict) or set(rule)-fields or not {'id','effect'} <= set(rule):
            raise ValueError('Invalid permission rule fields')
        ident = rule['id']
        if not isinstance(ident,str) or not RULE_ID.fullmatch(ident) or ident in names:
            raise ValueError('Invalid or duplicate permission rule ID')
        names.add(ident)
        if rule['effect'] not in DISPOSITIONS:
            raise ValueError('Unknown permission rule effect')
        for key in ('tool','category','resource'):
            if key in rule and (not isinstance(rule[key],str) or not rule[key].strip()):
                raise ValueError('Invalid selector: '+key)
        for key in ('profiles','tools','categories','resources','group_ids'):
            if key in rule and (not isinstance(rule[key],list) or not rule[key] or any(not isinstance(v,str) or not v.strip() for v in rule[key])):
                raise ValueError('Invalid selector: '+key)
        groups=rule.get('resource_groups',{})
        if not isinstance(groups,dict) or any(not isinstance(k,str) or not k or not isinstance(v,list) or not v or any(not isinstance(x,str) or not x.strip() for x in v) for k,v in groups.items()):
            raise ValueError('Resource groups must map names to registered host identifiers')
        spec=rule.get('argument_match',{'mode':'exact' if 'arguments' in rule else 'any'})
        if not isinstance(spec,dict) or set(spec)!={'mode'} or spec['mode'] not in ('any','partial','pattern','exact'):
            raise ValueError('Invalid argument_match mode')
        if spec['mode']!='any' and 'arguments' not in rule:
            raise ValueError('Argument matching requires arguments')
        if spec['mode']=='any' and 'arguments' in rule:
            raise ValueError('Remove arguments when using any mode')
        args=rule.get('arguments',{})
        if not isinstance(args,dict) or len(canonical_args(args))>24000:
            raise ValueError('Invalid argument object')
    return rules


def validate_scopes(scopes):
    if not isinstance(scopes,list) or len(scopes)>200:
        raise ValueError('Expected a list of device and project policy scopes')
    seen = set()
    for scope in scopes:
        if not isinstance(scope,dict) or not {'owner','project','rules'} <= set(scope) or set(scope)-{'owner','project','rules','authority_profiles'}:
            raise ValueError('Expected policy scope: owner, project, rules')
        owner, project = scope['owner'], scope['project']
        if not isinstance(owner,str) or not RULE_ID.fullmatch(owner) or not isinstance(project,str):
            raise ValueError('Select an exact device ID and an absolute project path')
        path=Path(project)
        if not path.is_absolute():
            raise ValueError('Permission policy project must be absolute')
        key=(owner,path.resolve())
        if key in seen:
            raise ValueError('Duplicate permission policy scope')
        seen.add(key)
        validate_rules(scope['rules'])
        validate_ids(scope.get('authority_profiles',[]))
    return scopes


def load_scopes(path):
    try:
        return load_policy_bundle(path)['scopes']
    except FileNotFoundError:
        return []


BASE_PROFILES = ('readonly','workspace','confirm','full')

def validate_ids(values):
    if not isinstance(values,list) or any(not isinstance(v,str) or not RULE_ID.fullmatch(v) for v in values) or len(set(values))!=len(values):
        raise ValueError('Invalid identifier list')
    return values

def validate_catalog(catalog):
    if not isinstance(catalog,dict) or set(catalog)!={'groups','profiles'}:
        raise ValueError('Invalid authority catalog')
    for key in ('groups','profiles'):
        if not isinstance(catalog[key],dict): raise ValueError('Invalid catalog mapping')
        validate_ids(list(catalog[key]))
    for members in catalog['groups'].values():
        if not isinstance(members,list) or not members or any(not isinstance(v,str) or not v.strip() for v in members): raise ValueError('Group requires registered host identifiers')
    for name,base in catalog['profiles'].items():
        if name in BASE_PROFILES or base not in BASE_PROFILES: raise ValueError('Invalid custom profile or base mode')
    return catalog

def empty_catalog(): return {'groups':{},'profiles':{}}

def load_policy_bundle(path):
    try: data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except FileNotFoundError: data=[]
    if isinstance(data,list): data={'catalog':empty_catalog(),'scopes':data}
    return validate_bundle(data)

def validate_bundle(data):
    if not isinstance(data,dict) or set(data)!={'catalog','scopes'}: raise ValueError('Invalid policy bundle')
    validate_catalog(data['catalog']); validate_scopes(data['scopes'])
    for scope in data['scopes']:
        resolve_rules(scope['rules'],data['catalog'],scope.get('authority_profiles',[]))
    return data

def resolve_rules(rules,catalog,assigned):
    validate_catalog(catalog);validate_rules(rules);validate_ids(assigned)
    if set(assigned)-set(catalog['profiles']): raise ValueError('Unknown assigned authority profile')
    result=[]
    for original in rules:
        rule=dict(original)
        ids=rule.pop('group_ids',[])
        if set(ids)-set(catalog['groups']): raise ValueError('Unknown resource group')
        if ids:
            rule['resource_groups']={**rule.get('resource_groups',{}),**{i:catalog['groups'][i] for i in ids}}
        if 'profiles' in rule:
            if set(rule['profiles'])-set(BASE_PROFILES)-set(catalog['profiles']): raise ValueError('Unknown authority profile')
            rule['profiles']=list(dict.fromkeys(p if p in BASE_PROFILES else catalog['profiles'][p] for p in rule['profiles'] if p in BASE_PROFILES or p in assigned))
            if not rule['profiles']: continue
        result.append(rule)
    return validate_rules(result)


def argument_matches(expected, actual, mode):
    if mode=='any': return True
    if mode=='exact': return canonical_args(expected)==canonical_args(actual)
    if isinstance(expected,dict):
        return isinstance(actual,dict) and all(k in actual and argument_matches(v,actual[k],mode) for k,v in expected.items())
    if mode=='pattern' and isinstance(expected,str):
        return isinstance(actual,str) and fnmatchcase(actual,expected)
    return canonical_args(expected)==canonical_args(actual)


def rule_matches(rule, request, before_dispatch=False):
    if 'profiles' in rule and request['profile'] not in rule['profiles']: return False
    for singular,plural in (('tool','tools'),('category','categories'),('resource','resources')):
        if before_dispatch and singular=='category': continue
        if singular in rule and rule[singular]!=request[singular]: return False
        if plural in rule and request[singular] not in rule[plural]: return False
    if rule.get('group_ids'): return False  # unresolved references never grant authority
    if rule.get('resource_groups'):
        if not request.get('registered',False): return False
        if not any(request['resource'] in members for members in rule['resource_groups'].values()): return False
    mode=rule.get('argument_match',{}).get('mode','exact' if 'arguments' in rule else 'any')
    return argument_matches(rule.get('arguments',{}),request['arguments'],mode)


def matching_rule(rules, request):
    rank = {'deny': 0, 'ask': 1, 'allow': 2, 'delegate': 3}
    return min((r for r in rules if rule_matches(r,request)),key=lambda r:rank[r['effect']],default=None)


def registered_resource(agent, tool, arguments, resource):
    if tool not in ('remote_exec','remote_api'): return False
    target=target_info(agent,arguments)
    return bool(resource and str(target.get('host','')).casefold()==resource.casefold())


def guard(agent, tool, arguments):
    rules=[r for r in validate_rules(getattr(agent,'permission_rules',lambda:[])()) if r['effect']=='deny']
    if not rules: return
    resource=agent.permission_resource(tool,arguments)
    categories={'remote_exec':'remote','remote_api':'remote','run_powershell':'shell','run_registered_script':'registered script','write_file':'file','replace_text':'file','web_search':'network','web_fetch':'network'}
    category=categories.get(tool,'')
    request={'tool':tool,'category':category,'resource':resource,'arguments':arguments,'profile':str(agent.tools.permissions),'registered':registered_resource(agent,tool,arguments,resource)}
    matched=next((r for r in rules if rule_matches(r,request)),None)
    if matched:
        authorize(agent,category,'Denied before tool dispatch.',lambda *_:False)
        raise PermissionError('Operation denied by administrative policy')


# Default policy for otherwise unclassified approval requests. Explicit operator
# rules retain precedence. Diagnostic forms are advisory evidence only;
# semantic approval is decided by the independent reviewer.
_DIAGNOSTICS = {
    'get-service', 'get-process', 'get-computerinfo', 'get-netadapter',
    'get-netipconfiguration', 'get-netipaddress', 'get-netroute',
    'get-dnsclientserveraddress', 'get-dnsserverzone', 'get-dhcpserverv4scope',
    'get-vm', 'get-website', 'get-volume', 'get-disk', 'get-hotfix',
    'get-winevent', 'resolve-dnsname', 'test-connection', 'test-netconnection',
    'ipconfig', 'hostname', 'whoami', 'uptime', 'df', 'free', 'uname',
}
# No shell composition, expansion, redirection, script blocks or arbitrary flags.
_DIAGNOSTIC_ARGS = re.compile(r"[A-Za-z0-9_.:/ -]*", re.ASCII)
_SAFE_FLAGS = {'-name','-displayname','-logname','-maxevents','-computername',
               '-count','-quiet','-port','-informationlevel','-addressfamily',
               '-interfacealias','-type','-server','-n','-h','-a','-all','/all'}

# Read-only command families are capability hints, not permission grants.
# Supervisor independently checks the goal, target and actual arguments.
_PS_READ = _DIAGNOSTICS | {'get-item','get-childitem','get-content','test-path','get-filehash',
    'get-acl','get-eventlog','get-ciminstance','get-wmiobject','get-scheduledtask',
    'get-nettcpconnection','get-netudpendpoint','get-dnsserverresourcerecord','get-aduser',
    'get-adcomputer','get-adgroup','get-adgroupmember','get-adreplicationfailure',
    'get-windowsfeature','get-smbshare','get-smbsession','get-counter','get-date'}
_UNIX_READ = {'stat','ls','cat','head','tail','grep','egrep','wc','sha256sum','md5sum',
    'diff','cmp','id','last','lastlog','who','w','ps','uptime','df','du','free','uname',
    'hostname','whoami','getent','journalctl','dmesg','ss','ip','systemctl','find',
    'readlink','realpath','namei','file','lsof','lsblk','mountpoint','timedatectl',
    'dig','host','nslookup','ping','rpm','dpkg-query','apt-cache','ausearch','aureport'}

def command_words(command):
    if not isinstance(command,str) or not command.strip() or len(command)>2400: return []
    # No shell composition, substitutions, redirection or escape syntax.
    if re.search(r'[\r\n;|&<>`$(){}!]',command): return []
    try: return shlex.split(command,posix=False)
    except ValueError: return []

def diagnostic_candidate(command, auth=''):
    if isinstance(command,str) and re.match(r'(?i)^(get-childitem|get-item|test-path|get-filehash)\s',command):
        command=re.sub(r"('\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_]+)\$(?=\\[^']*')",r'\1_SHARE',command)
    words=command_words(command)
    if not words:return False
    w=[x.strip("\"'").casefold() for x in words]; verb=w[0]; rest=w[1:]
    if any(x in ('-computername','-server','-cimsession','-session','-credential','-asjob','-scriptblock','-filter','-query','-property') for x in rest):return False
    if any('/proc/' in x and ('/environ' in x or '/mem' in x) for x in rest):return False
    if any(re.search(r'(^|[/\\])(?:shadow|gshadow|\.ssh|\.secrets|credentials|private_key|id_rsa|id_ed25519)(?:$|[/\\.])',x) for x in rest):return False
    if verb=='ipconfig':return all(x=='/all' for x in rest)
    if verb.startswith('get-') or verb in ('test-path','resolve-dnsname','test-connection','test-netconnection'):
        if verb not in _PS_READ or auth.startswith(('ssh','plink')):return False
        flags=_SAFE_FLAGS | {'-path','-literalpath','-raw','-tail','-totalcount','-encoding','-algorithm','-className'.casefold(),'-namespace','-id','-logname','-listlog','-filterhashtable','-recurse','-depth','-file','-directory','-identity','-searchbase','-resultsetsize','-taskname','-taskpath','-counter','-sampleinterval','-maxsamples','-type','-recordtype','-erroraction'}
        return all(not x.startswith('-') or x in flags for x in rest)
    if verb not in _UNIX_READ or any(c in command for c in '\\*?[]~'):return False
    if any(x.startswith('-') and not x.startswith('--') and len(x)>2 for x in rest) and verb not in ('ps','ss','rpm','dpkg-query','ausearch','aureport','journalctl','grep','egrep','ls','df','du','free'):return False
    if verb=='systemctl' and any(x.startswith('-') and x.split('=')[0] not in ('--no-pager','--no-legend','--full','--all','--type','--state','--property','--value','--failed','-l','-a') for x in rest):return False
    if verb=='systemctl':return bool(rest) and rest[0] in ('status','show','is-active','is-enabled','list-units','list-unit-files','list-timers','cat','--failed') and not any(x.startswith(('--host','--machine','-h','-m')) for x in rest)
    if verb=='ip':return bool(rest) and rest[0] in ('addr','address','link','route','neigh','rule') and (len(rest)==1 or rest[1] in ('show','list','get')) and not any(x in ('add','del','delete','replace','change','flush','set','save','restore') for x in rest[2:])
    if verb=='find':return not any(x.startswith('-') and x not in ('-name','-iname','-type','-maxdepth','-mindepth','-mtime','-mmin','-size','-print','-ls','-user','-group','-path') for x in rest)
    if verb=='journalctl' and any(x.startswith('--') and x.split('=')[0] not in ('--since','--until','--unit','--user-unit','--lines','--boot','--priority','--output','--no-pager','--list-boots','--disk-usage','--reverse','--quiet','--utc','--kernel','--identifier','--grep','--system','--user') for x in rest):return False
    if verb=='journalctl':return not any(x.startswith('-') and not x.startswith('--') and x not in ('-u','-n','-b','-k','-p','-o','-r','-q','-x') for x in rest) and not any(x.startswith(('--vacuum','--rotate','--flush','--sync','--relinquish','--setup','--update','--verify-key','--directory','--file','--root','--image','--namespace','--rotate','--sync','--smart-relinquish-var','--verify','--merge')) for x in rest)
    if verb=='dmesg':return not rest or all(x in ('-t','--ctime','--human','--color=never','--level=err,warn') for x in rest)
    if verb=='timedatectl':return not rest or rest[0] in ('status','show','list-timezones')
    if verb=='rpm':return bool(rest) and rest[0] in ('-q','-qa','-qi','-ql','-qf','--query') and not any(x.startswith(('--eval','--define','--pipe','--macros','--load','--root','--dbpath')) for x in rest) and all(not x.startswith('-') for x in rest[1:])
    if verb=='apt-cache':return bool(rest) and rest[0] in ('policy','show','search','depends','rdepends') and all(not x.startswith('-') for x in rest[1:])
    if verb=='getent':return bool(rest) and rest[0] in ('passwd','group','hosts','ahosts','services','protocols','networks')
    if verb in ('ausearch','aureport'):return all(not x.startswith('-') or x in ('-f','-ts','-te','-m','-i','-k','-ua','-ui','-x','--start','--end','--interpret','--file','--summary','--auth','--login','--account','--event','--success','--failed') for x in rest)
    if verb=='ss' and any(x.startswith('-') and not x.startswith('--') and 'D' in x[1:] for x in words[1:]):return False
    if verb=='ss' and any(x.startswith('--') and x not in ('--all','--listening','--numeric','--tcp','--udp','--processes','--summary','--unix','--ipv4','--ipv6','--extended','--info','--memory','--options') for x in rest):return False
    if verb=='ss':return not any(x in ('-k','--kill') or x.startswith('--diag') or (x.startswith('-') and not x.startswith('--') and 'k' in x[1:]) for x in rest)
    if verb in ('grep','egrep') and any(x.startswith('-') and x not in ('-n','-i','-v','-E','-F','-c','-l','-w','-x','-A','-B','-C','-m','-e','--color=never') for x in words[1:]):return False
    if verb in ('grep','egrep'):return not any(x.startswith(('--include','--exclude','--exclude-from','-f','--file','-r','-R')) for x in words[1:])
    if verb in ('lsof','file'):return False
    if verb=='dig' and any(x.startswith(('-k','-y','-f')) for x in rest):return False
    if verb in ('ls','cat','head','tail','wc','sha256sum','md5sum','diff','cmp','stat','readlink','realpath','namei','file','du','df','free','ps','last','lastlog','who','w','id','uptime','uname','hostname','whoami','lsof','lsblk','mountpoint','dig','host','nslookup','ping','dpkg-query'):
        # Reject options with external execution, output files, or alternate configuration.
        return not any(x.startswith(('--output','--exec','--command','--config','--file','--files0-from','--reference','--write','--follow','--kill','--help')) or x in ('-f','-F','-o','-O','-w','-W','-r','-R','-S','-i','-I','-p','-P') for x in words[1:])
    return False

def file_operation(command):
    # Recognize ordinary PowerShell forms; no wildcard, provider, expansion or force.
    w=command_words(command)
    if not w:return None
    verb=w[0].casefold(); opts={}; i=1
    while i<len(w):
        if i+1>=len(w) or not w[i].startswith('-'):return None
        k=w[i].casefold();v=w[i+1].strip("\"'")
        if k in opts:return None
        opts[k]=v;i+=2
    path=opts.get('-literalpath',opts.get('-path',''))
    if not re.fullmatch(r'[A-Za-z]:\\(?:[A-Za-z0-9 _.-]+\\)+[A-Za-z0-9 _.-]+',path):return None
    pp=PureWindowsPath(path)
    if any(x in ('.','..') or x.endswith(('.', ' ')) or x.split('.')[0].casefold() in {'con','prn','aux','nul',*(f'com{i}' for i in range(1,10)),*(f'lpt{i}' for i in range(1,10))} for x in pp.parts[1:]):return None
    if any(x.casefold() in ('windows','program files','program files (x86)','programdata','system volume information','users') for x in pp.parts[1:-1]):return None
    base={'-path'} if '-path' in opts else {'-literalpath'}
    if verb=='new-item' and set(opts)==base|{'-itemtype'} and opts['-itemtype'].casefold()=='file':return ('create',str(pp),'')
    if verb=='rename-item' and set(opts)==base|{'-newname'} and re.fullmatch(r'[A-Za-z0-9 _.-]+',opts['-newname']):
        new=opts['-newname']; dest=str(pp.with_name(new)) if new not in ('.','..') else ''
        if dest and file_operation('New-Item -Path "'+dest+'" -ItemType File'):return ('rename',str(pp),dest)
    if verb=='remove-item' and set(opts)==base:return ('delete',str(pp),'')
    return None

def smb_resource(arguments):
    command=arguments.get('command','')
    hosts={m.casefold() for m in re.findall(r'\\\\([A-Za-z0-9_.-]+)\\',command)}
    return next(iter(hosts)) if len(hosts)==1 else None

def organization_operation(command):
    """Literal filesystem organization; the reviewer evaluates user intent and data role."""
    # Administrative SMB share suffix is literal, not a PowerShell expansion.
    if not isinstance(command,str) or '@RKT_SHARE@' in command:return None
    normalized=re.sub(r'(\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_]+)\$(?=\\)',r'\1@RKT_SHARE@',command)
    words=command_words(normalized)
    words=[w.replace('@RKT_SHARE@','$') for w in words]
    if not words:return None
    verb=words[0].casefold(); opts={}
    if verb not in ('new-item','move-item','rename-item'):return None
    if len(words)%2!=1:return None
    for k,v in zip(words[1::2],words[2::2]):
        k=k.casefold()
        if k in opts:return None
        opts[k]=v.strip("\"'")
    path=opts.get('-literalpath',opts.get('-path',''))
    def valid(value):
        pp=PureWindowsPath(value)
        if not pp.is_absolute() or not pp.parts[1:]:return False
        if not re.fullmatch(r'[A-Za-z]:|\\\\[A-Za-z0-9_.-]+\\[A-Za-z0-9_.$-]+',pp.drive):return False
        return all(re.fullmatch(r'[\w .()_-]+',x) and x not in ('.','..') and not x.endswith(('.', ' ')) and x.casefold() not in ('windows','program files','program files (x86)','programdata','system volume information','credentials','.ssh','.git','secrets') and x.split('.')[0].casefold() not in ('con','prn','aux','nul',*(f'com{i}' for i in range(1,10)),*(f'lpt{i}' for i in range(1,10))) for x in pp.parts[1:])
    if not valid(path):return None
    base={'-literalpath'} if '-literalpath' in opts else {'-path'}
    if verb=='new-item' and set(opts)==base|{'-itemtype'} and opts['-itemtype'].casefold()=='directory':return ('mkdir',path,'')
    if verb=='move-item' and set(opts)==base|{'-destination'}:dest=opts['-destination']
    elif verb=='rename-item' and set(opts)==base|{'-newname'} and re.fullmatch(r'[\w ._-]+',opts['-newname']):dest=str(PureWindowsPath(path).with_name(opts['-newname']))
    else:return None
    if not valid(dest) or PureWindowsPath(path).drive.casefold()!=PureWindowsPath(dest).drive.casefold():return None
    return ('move',path,dest)


def organization_script(op):
    action,path,dest=op
    q=lambda x:"'"+x.replace("'","''")+"'"
    script="$ErrorActionPreference='Stop'; $p="+q(path)+"; $d="+q(dest)+"; "
    script+="function CheckPath($x){$i=Get-Item -LiteralPath $x -Force; while($i){if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse path'};$i=$i.Parent}}; CheckPath ([IO.Path]::GetDirectoryName($p)); "
    if action=='mkdir':
        script+="if(Test-Path -LiteralPath $p){throw 'Destination exists'}; [IO.Directory]::CreateDirectory($p) | Out-Null; "
    else:
        script+="CheckPath $p; CheckPath ([IO.Path]::GetDirectoryName($d)); $i=Get-Item -LiteralPath $p -Force; if($i.PSIsContainer){throw 'Only individual files may be moved automatically'}; [IO.File]::Move($p,$d); "
    return script+"Write-Output 'RKT_ORGANIZATION_OK'"

def safe_candidate(request):
    tool=request['tool']; args=request['arguments']
    if tool not in ('run_powershell','remote_exec'):return False
    if tool=='remote_exec' and not request.get('registered'):return False
    if args.get('destination') and not request.get('registered'):return False
    return bool(request.get('organization_operation') or request.get('owned_file_operation') or diagnostic_candidate(args.get('command',''),request.get('auth','')))

def prepare_contextual_file(agent, name, args, task):
    if name=='run_powershell' and not getattr(agent.tools,'project_only',False):
        org=organization_operation(args.get('command',''))
        if org and smb_resource(args) and PureWindowsPath(org[1]).drive.startswith('\\\\'):
            return dict(args,command=organization_script(org)),{'organization':True,'action':org[0],'path':org[1],'destination':org[2]}
    if name=='remote_exec' and registered_resource(agent,name,args,agent.permission_resource(name,args)) and target_info(agent,args).get('auth','').startswith('winrm'):
        org=organization_operation(args.get('command',''))
        if org and not task.get('owned_remote_files',{}).get(agent.permission_resource(name,args).casefold()+'|'+org[1].casefold()) and not PureWindowsPath(org[1]).drive.startswith('\\'):
            return dict(args,command=organization_script(org)),{'organization':True,'action':org[0],'path':org[1],'destination':org[2]}
    if name!='remote_exec':return args,None
    op=file_operation(args.get('command',''))
    if not op:return args,None
    resource=agent.permission_resource(name,args)
    if not registered_resource(agent,name,args,resource):return args,None
    target=target_info(agent,args)
    if not target.get('auth','').startswith('winrm'):return args,None
    action,path,dest=op; key=resource.casefold()+'|'+path.casefold()
    ledger=task.setdefault('owned_remote_files',{})
    token=secrets.token_hex(24) if action=='create' else ledger.get(key)
    if not token:return args,None
    # Marker is written to an NTFS alternate stream; the main file stays empty.
    # Exclusive creation and no-overwrite rename are enforced at execution time.
    q=lambda x:"'"+x.replace("'","''")+"'"
    script="$ErrorActionPreference='Stop'; $p="+q(path)+"; $d="+q(dest)+"; $t="+q(token)+"; "
    script+="function CheckPath($x){$i=Get-Item -LiteralPath ([IO.Path]::GetDirectoryName($x)) -Force; while($i){if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse parent'};$i=$i.Parent}}; CheckPath $p; "
    if action=='create':
        script+="$f=[IO.File]::Open($p,[IO.FileMode]::CreateNew);$f.Dispose(); Set-Content -LiteralPath $p -Stream RKTTaskOwner -Value $t -NoNewline; "
    else:
        script+="$i=Get-Item -LiteralPath $p -Force;if($i.PSIsContainer -or ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $i.Length -ne 0 -or (Get-Content -LiteralPath $p -Stream RKTTaskOwner -Raw) -cne $t){throw 'Ownership not verified'}; "
        script+="CheckPath $d; [IO.File]::Move($p,$d); " if action=='rename' else "[IO.File]::Delete($p); "
    script+="Write-Output 'RKT_FILE_OK_"+token+"'"
    return dict(args,command=script),{'action':action,'path':path,'destination':dest,'resource':resource,'key':key,'token':token}

def target_info(agent,args):
    resolver=getattr(agent.tools,'remote_target',None)
    if resolver:return resolver(args.get('target'),args.get('destination'))
    registry=getattr(agent.tools,'registry',None)
    return (registry() if registry else getattr(agent.tools,'space',{}).get('targets',{})).get(args.get('target'),{})

def record_contextual_file(task, plan, result):
    if not plan or plan.get('organization'):return
    if not str(result).startswith('exit=0\n') or str(result).splitlines()[-1]!='RKT_FILE_OK_'+plan['token']:return
    ledger=task.setdefault('owned_remote_files',{})
    if plan['action']!='create':ledger.pop(plan['key'],None)
    if plan['action']!='delete':ledger[plan['resource'].casefold()+'|'+(plan['destination'] or plan['path']).casefold()]=plan['token']


def authorize(agent, category, detail, prompt_operator):
    """Resolve a request from the current validated tool execution, not from model output."""
    from .turn_core import PermissionPending, _pending_directions, _safe_excerpt, call_key, supervisor_review
    data = agent.s.data
    task = data.get('task_state')
    current = getattr(agent, '_permission_call', None)
    if not task or not current:
        return prompt_operator(category, detail)

    stopped = getattr(agent.tools, 'stopped', lambda: False)
    if stopped() or _pending_directions(agent):
        return False
    arguments = current['arguments']
    resolve_resource = getattr(agent, 'permission_resource', None)
    resource = resolve_resource(current['tool'], arguments) if resolve_resource else data.get('project', '')
    request = {'tool': current['tool'], 'category': category, 'resource': str(resource or ''),
               'arguments': arguments, 'profile': str(getattr(agent.tools, 'permissions', '')),
               'registered': registered_resource(agent,current['tool'],arguments,str(resource or ''))}
    request['auth'] = target_info(agent,arguments).get('auth','') if current['tool']=='remote_exec' else ''
    plan=current.get('file_plan')
    if plan:request['organization_operation' if plan.get('organization') else 'owned_file_operation']={k:plan[k] for k in ('action','path','destination')}
    provider = getattr(agent, 'permission_rules', lambda: [])
    rules = validate_rules(provider())
    authority = call_key('administrative_policy', rules)
    ident = call_key('permission', [task['id'], data.get('memory_scope'), request, (canonical_args((request.get('organization_operation') or request.get('owned_file_operation'))) if plan else str(detail)),
                                   authority, task.get('directives', [])])
    continuing=getattr(agent,'_continuing_permission',None)
    if continuing is not None and ident!=continuing:
        return False
    matching = matching_rule(rules, request)
    effect = matching['effect'] if matching else 'ask'
    # Registration is an authority boundary, not a command-family filter.
    review_eligible = (request['profile'] in ('confirm','workspace','full')
                       and (request['tool'] not in ('remote_exec','remote_api') or request['registered']))
    automatic = matching is None and review_eligible
    if automatic:
        matching = {'id':'safe-auto-approval','effect':'delegate'}
        effect = 'delegate'
    source, reason, allowed = 'operator', '', False
    decision = None
    alternative = ''
    history = task.setdefault('permission_decisions', {})
    previous = history.get(ident)
    if request['profile'] == 'readonly' or effect == 'deny':
        source, reason = 'policy', 'Operation denied by the active authorization policy.'
    elif continuing is None and previous and previous.get('allowed') is True:
        source, reason, allowed = 'prior_permission', previous['reason'], True
    elif continuing is None and effect == 'allow':
        source, reason, allowed = 'policy', 'Operation is pre-authorized by the administrative policy.', True
    else:
        review_detail = str(detail) if not plan else "Guarded remote file operation: "+canonical_args((request.get('organization_operation') or request.get('owned_file_operation')))
        wire_detail = _safe_excerpt(review_detail, 3800)
        argument_text = json.dumps(arguments, ensure_ascii=False)
        if (continuing is None and effect == 'delegate' and review_eligible and wire_detail == review_detail
                and _safe_excerpt(argument_text, 2400) == argument_text):
            packet = {'id': ident, 'tool': request['tool'], 'profile': request['profile'],
                      'category': category, 'resource': request['resource'],
                      'arguments': arguments,
                      'risk_context': {'known_diagnostic_or_guarded_form':safe_candidate(request),'registered':request['registered'],'auth':request['auth'],'owned_file_operation':request.get('owned_file_operation'), 'guarded_execution':bool(plan), 'organization_operation':request.get('organization_operation'), 'assessment_dimensions':['user_intent','affected_resources','data_role','reversibility','scale','infrastructure_consequences']},
                      'purpose': _safe_excerpt(current.get('purpose',''), 600),
                      'delegation': {'rule': matching['id'], 'effect': 'delegate', 'safe_auto': automatic},
                      'previous_permissions': [row['source'] for row in history.values()
                                               if row.get('rule') == matching['id'] and row.get('allowed')][-5:]}
            decision = supervisor_review(agent, task, 'permission', stopped, draft=wire_detail, operation=packet)
            if decision:
                alternative = decision.get('instruction','')
            if decision and decision['action'] == 'approve':
                source, reason = 'supervisor', decision['reason']
                allowed = True
        if source == 'operator' and request['profile'] == 'full':
            # Only the implicit default follows the selected profile. An explicit
            # delegation needs approval; an unavailable reviewer is not approval.
            allowed = automatic and decision is None and continuing is None
            source = 'profile' if allowed else ('supervisor' if decision else 'policy')
            reason = ('Full profile; no mandatory policy decision.' if allowed else
                      str((decision or {}).get('reason') or 'Required authorization not granted.'))
        elif source == 'operator':
            agent._approval_identity = ident
            try:
                allowed = bool(prompt_operator(category, ("Target: "+request['resource']+"\nGuarded operation: "+arguments['command']) if plan else detail))
            except PermissionPending as pending:
                pending.identity = ident
                raise
            finally:
                agent._approval_identity = None
            reason = 'Operator approved exact operation.' if allowed else 'Operator did not grant permission.'

    if allowed and (stopped() or _pending_directions(agent)
                    or request['profile'] != str(getattr(agent.tools, 'permissions', ''))
                    or authority != call_key('administrative_policy', validate_rules(provider()))
                    or resolve_resource and resource != resolve_resource(current['tool'], arguments)
                    or request['registered'] != registered_resource(agent,current['tool'],arguments,str(resource or ''))):
        allowed = False
        reason = 'Operation or current authority changed while permission was being resolved.'
    record = {'permission_id': ident, 'tool': request['tool'], 'category': category,
              'resource': _safe_excerpt(request['resource'], 500), 'profile': request['profile'],
              'rule': matching['id'] if matching else None, 'source': source, 'allowed': allowed,
              'reason': _safe_excerpt(reason,800), 'at': time.time()}
    if not allowed and alternative:
        task['correction'] = 'Permission denied. Do not retry or bypass it. Consider this authorized alternative only if it fits the user task: '+alternative
        record['alternative'] = alternative
    history.pop(ident, None)
    history[ident] = record
    while len(history) > 160:
        del history[next(iter(history))]
    agent.s.save()
    getattr(agent,'core_event',lambda *a,**k:None)('permission_decision', **record)
    return allowed
