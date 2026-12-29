"""Per-device credentials, RFC 6238 TOTP and expiring hash-only sessions.
Legacy single-factor tokens are supported only if explicitly enabled on the server.
"""
import argparse, base64, hashlib, hmac, re, secrets, time, threading, struct, sqlite3, json
from .service import ROOT, read
from pathlib import Path
from contextlib import contextmanager
from urllib.parse import quote, urlencode

SCOPES={'monitor','inference','chat','media','models','schedules'}

def scope_for(path,method):
    if path.startswith('/desktop/v1/media/'):return 'media'
    if path=='/desktop/v1/tokenize' or path.startswith('/desktop/v1/inference'):return 'inference'
    if path=='/desktop/v1/profile' or path=='/desktop/v1/models' and method=='POST':return 'models'
    if path.startswith('/desktop/v1/professional/'):return 'schedules'
    if path.startswith(('/desktop/v1/chats','/desktop/v1/client','/desktop/v1/projects')):return 'chat'
    return 'monitor'

DEVICE = re.compile(r'[0-9a-f]{32}\.[A-Za-z0-9_-]{64}')
def totp(secret, counter):
    key=base64.b32decode(secret,casefold=True)
    digest=hmac.new(key,struct.pack('>Q',counter),hashlib.sha1).digest()
    offset=digest[-1]&15
    return f'{(struct.unpack(">I",digest[offset:offset+4])[0]&0x7fffffff)%1000000:06d}'

class Tokens:
    def __init__(self,path,allow_legacy=True,session_seconds=43200,single_factor_device_ids=()):
        self.path=Path(path); self.dbpath=self.path.with_suffix('.sqlite3'); self.dbpath.parent.mkdir(parents=True,exist_ok=True)
        self.allow_legacy=allow_legacy; self.session_seconds=session_seconds; self.lock=threading.RLock()
        if not isinstance(single_factor_device_ids,(list,tuple,set)) or any(not isinstance(x,str) or not re.fullmatch(r'[0-9a-f]{32}',x) for x in single_factor_device_ids):
            raise ValueError('Invalid single-factor device ID list')
        self.single_factor_device_ids=frozenset(single_factor_device_ids)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, data TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, device TEXT NOT NULL, expires REAL NOT NULL, generation INTEGER NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS sessions_device ON sessions(device)')
            db.execute('CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at REAL, device TEXT, action TEXT)')
            if not db.execute("SELECT 1 FROM metadata WHERE key='imported'").fetchone():
                for ident,item in (read(self.path) if self.path.exists() else {}).items():
                    db.execute('INSERT OR IGNORE INTO devices VALUES(?,?)',(ident,json.dumps(item)))
                db.execute("INSERT INTO metadata VALUES('imported')")
    @contextmanager
    def db(self):
        conn=sqlite3.connect(self.dbpath,timeout=10,isolation_level='IMMEDIATE')
        try:
            with conn:yield conn
        finally:conn.close()
    def entries(self):
        with self.db() as db: return {i:json.loads(d) for i,d in db.execute('SELECT id,data FROM devices')}
    def _create(self,label,mfa,scopes=None,expires_at=None,device_only=False):
        if scopes is not None and (not isinstance(scopes,(list,set,tuple)) or not set(scopes)<=SCOPES):raise ValueError('Unknown token scope')
        if expires_at is not None and (not isinstance(expires_at,(int,float)) or not time.time()<expires_at<time.time()+3660*86400):raise ValueError('Invalid token expiry')
        if not label.strip(): raise ValueError('Device label required')
        ident=secrets.token_hex(16); token=ident+'.'+secrets.token_urlsafe(48)
        item={'label':label[:100],'hash':hashlib.sha256(token.encode()).hexdigest(),'created':time.time(),'revoked':False,'mfa':mfa,'last_counter':-1,'failures':0,'locked_until':0}
        item.update(scopes=sorted(SCOPES if scopes is None else scopes),expires_at=expires_at)
        if device_only and not mfa:item["device_only"]=True
        if mfa:item['totp_secret']=base64.b32encode(secrets.token_bytes(20)).decode()
        with self.db() as db:db.execute('INSERT INTO devices VALUES(?,?)',(ident,json.dumps(item)))
        # Compatibility for old diagnostic tests/tools: only an initial hash-only legacy record, no TOTP secret.
        if not mfa and not self.path.exists():self.path.write_text('{}',encoding='utf-8')
        return token,item
    def issue_device(self,label,scopes=None,expires_at=None):
        return {"token":self._create(label,False,scopes,expires_at,device_only=True)[0]}
    def issue(self,label):return self._create(label,False)[0]
    def issue_mfa(self,label,issuer='RKT AI',scopes=None,expires_at=None):
        token,item=self._create(label,True,scopes,expires_at); secret=item['totp_secret']
        uri='otpauth://totp/'+quote(issuer+':'+label,safe='')+'?'+urlencode({'secret':secret,'issuer':issuer,'algorithm':'SHA1','digits':6,'period':30})
        return {'token':token,'secret':secret,'uri':uri}
    def upgrade_mfa(self,ident,issuer='RKT AI'):
        """Enroll existing device without changing its ID or bearer secret."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT data FROM devices WHERE id=?',(ident,)).fetchone()
            if not row:raise KeyError(ident)
            item=json.loads(row[0]);
            if item['revoked'] or item.get('mfa'):raise ValueError('Only active legacy devices can be enrolled')
            secret=base64.b32encode(secrets.token_bytes(20)).decode();item.update(mfa=True,totp_secret=secret,last_counter=-1,failures=0,locked_until=0);db.execute('UPDATE devices SET data=? WHERE id=?',(json.dumps(item),ident))
        uri='otpauth://totp/'+quote(issuer+':'+item['label'],safe='')+'?'+urlencode({'secret':secret,'issuer':issuer,'algorithm':'SHA1','digits':6,'period':30})
        return {'token':'(use existing device token)','secret':secret,'uri':uri}
    def reset_mfa(self,ident,enabled=True,issuer='RKT AI'):
        """Operator action. Invalidate sessions, preserve device identity and history."""
        if type(enabled) is not bool:raise ValueError('Expected boolean')
        if not enabled and not (self.allow_legacy or ident in self.single_factor_device_ids):raise PermissionError('Single-factor access is disabled for this device')
        with self.lock,self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT data FROM devices WHERE id=?',(ident,)).fetchone()
            if not row:raise KeyError(ident)
            item=json.loads(row[0])
            if item['revoked']:raise ValueError('Revoked device')
            item.update(mfa=enabled,last_counter=-1,failures=0,locked_until=0,generation=item.get('generation',0)+1)
            item.pop('totp_secret',None)
            if enabled:item['totp_secret']=base64.b32encode(secrets.token_bytes(20)).decode()
            db.execute('UPDATE devices SET data=? WHERE id=?',(json.dumps(item),ident))
            db.execute('INSERT INTO audit(at,device,action) VALUES(?,?,?)',(time.time(),ident,'mfa_reset' if enabled else 'mfa_disabled'))
            db.execute('DELETE FROM sessions WHERE device=?',(ident,))
        if not enabled:return {'mfa':False}
        secret=item['totp_secret']
        uri='otpauth://totp/'+quote(issuer+':'+item['label'],safe='')+'?'+urlencode({'secret':secret,'issuer':issuer,'algorithm':'SHA1','digits':6,'period':30})
        return {'token':'(use existing device token)','secret':secret,'uri':uri,'mfa':True}

    def device_policy(self,token):
        ident,item=self._device(token,self.entries()) if isinstance(token,str) else (None,None)
        if not item or not item.get('mfa') and not (item.get("device_only") is True or self._single_factor_allowed(ident)):raise PermissionError('Invalid credentials')
        return {'totp_required':bool(item.get('mfa'))}
    def _single_factor_allowed(self,ident):
        return self.allow_legacy or ident in self.single_factor_device_ids
    def _device(self,token,entries):
        if not DEVICE.fullmatch(token):return None,None
        ident=token.split('.')[0]; item=entries.get(ident)
        if item and not item['revoked'] and (item.get('expires_at') is None or item['expires_at']>time.time()) and hmac.compare_digest(item['hash'],hashlib.sha256(token.encode()).hexdigest()):return ident,item
        return None,None
    def login(self,token,code,now=None):
        now=time.time() if now is None else now
        if not isinstance(token,str) or not isinstance(code,str) or not DEVICE.fullmatch(token):raise PermissionError('Invalid credentials')
        ident=token.split('.')[0]
        # SQLite write transaction serializes replay protection across GUI/service instances.
        with self.lock,self.db() as db:
            db.execute('BEGIN IMMEDIATE'); row=db.execute('SELECT data FROM devices WHERE id=?',(ident,)).fetchone(); item=json.loads(row[0]) if row else None
            valid=bool(item and not item['revoked'] and (item.get('expires_at') is None or item['expires_at']>time.time()) and hmac.compare_digest(item['hash'],hashlib.sha256(token.encode()).hexdigest()))
            if not valid:raise PermissionError('Invalid credentials')
            if not item.get('mfa'):raise PermissionError('Create a two-factor device token on server')
            if item.get('locked_until',0)>now:raise PermissionError('Too many attempts; try later')
            match=next((x for x in range(int(now)//30-1,int(now)//30+2) if x>item.get('last_counter',-1) and re.fullmatch(r'\d{6}',code) and hmac.compare_digest(totp(item['totp_secret'],x),code)),None)
            if match is None:
                item['failures']=item.get('failures',0)+1
                if item['failures']>=5:item['locked_until']=now+300;item['failures']=0
                db.execute('UPDATE devices SET data=? WHERE id=?',(json.dumps(item),ident));db.commit();raise PermissionError('Invalid or already used one-time code')
            item.update(last_counter=match,failures=0,locked_until=0,last_login=now);db.execute('UPDATE devices SET data=? WHERE id=?',(json.dumps(item),ident))
            db.execute('DELETE FROM sessions WHERE expires<=?',(now,))
            key='session.'+secrets.token_urlsafe(48); expiry=min(now+self.session_seconds,item.get('expires_at') or float('inf'))
            db.execute('INSERT INTO sessions VALUES(?,?,?,?)',(hashlib.sha256(key.encode()).hexdigest(),ident,expiry,item.get('generation',0)))
            db.execute('INSERT INTO audit(at,device,action) VALUES(?,?,?)',(now,ident,'login'))
            return {'session_token':key,'expires_at':expiry,'device':ident}
    def authenticate(self,token):
        entries=self.entries()
        if token.startswith('session.'):
            with self.db() as db:
                s=db.execute('SELECT device,expires,generation FROM sessions WHERE hash=?',(hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
            if s and s[1]>time.time() and s[0] in entries and not entries[s[0]]['revoked'] and entries[s[0]].get('mfa') and s[2]==entries[s[0]].get('generation',0) and (entries[s[0]].get('expires_at') is None or entries[s[0]]['expires_at']>time.time()):return s[0]
            return None
        ident,item=self._device(token,entries)
        if item and not item.get('mfa') and (item.get("device_only") is True or self._single_factor_allowed(ident)):return ident
    def allowed(self,ident,scope):
        item=self.entries().get(ident)
        return bool(item and not item['revoked'] and (item.get('expires_at') is None or item['expires_at']>time.time()) and scope in item.get('scopes',SCOPES))
    def audit(self,ident,action):
        # Never store URL arguments, prompts, headers, TOTP or secrets.
        with self.db() as db:
            db.execute('INSERT INTO audit(at,device,action) VALUES(?,?,?)',(time.time(),ident,action[:150]));db.execute('DELETE FROM audit WHERE id <= (SELECT max(id) FROM audit)-10000')
    def recent(self,limit=100):
        with self.db() as db:return [{'at':a,'device':d,'action':s} for a,d,s in db.execute('SELECT at,device,action FROM audit ORDER BY id DESC LIMIT ?',(max(1,min(1000,int(limit))),))]
    def rotate(self,ident):
        # Preserve owner ID and history. Change bearer hash and invalidate all old sessions via generation.
        with self.lock,self.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT data FROM devices WHERE id=?',(ident,)).fetchone()
            if not row:raise KeyError(ident)
            item=json.loads(row[0]);
            if item['revoked']:raise ValueError('Revoked device')
            token=ident+'.'+secrets.token_urlsafe(48);item['hash']=hashlib.sha256(token.encode()).hexdigest();item['generation']=item.get('generation',0)+1
            db.execute('UPDATE devices SET data=? WHERE id=?',(json.dumps(item),ident))
            db.execute('DELETE FROM sessions WHERE device=?',(ident,))
        self.audit(ident,'rotate');return token
    def revoke(self,ident):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE'); row=db.execute('SELECT data FROM devices WHERE id=?',(ident,)).fetchone()
            if not row:raise KeyError(ident)
            item=json.loads(row[0]);item['revoked']=True;db.execute('UPDATE devices SET data=? WHERE id=?',(json.dumps(item),ident))
            db.execute('DELETE FROM sessions WHERE device=?',(ident,))
            db.execute('INSERT INTO audit(at,device,action) VALUES(?,?,?)',(time.time(),ident,'revoke'))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['issue','list','revoke']);p.add_argument('value',nargs='?');a=p.parse_args();t=Tokens(ROOT/'runtime/devices.json')
    if a.action=='issue':print(json.dumps(t.issue_device(a.value or 'Windows client'),ensure_ascii=False,indent=2))
    elif a.action=='revoke':t.revoke(a.value)
    else:
        for k,v in t.entries().items():print(k,v['label'],'revoked' if v['revoked'] else 'active','TOTP' if v.get('mfa') else 'legacy')
