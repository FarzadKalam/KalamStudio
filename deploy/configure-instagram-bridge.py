"""Install a scoped TazeSystem credential without rebuilding or logging secrets."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

REMOTE = r'''
import ast,datetime,json,pathlib,re,shutil,subprocess,sys,time,urllib.request,urllib.parse
values=json.load(sys.stdin)
url=values['url']; token=values['token']
parsed=urllib.parse.urlsplit(url)
assert parsed.scheme=='https' and parsed.hostname and not parsed.username and not parsed.password
assert parsed.path.endswith('/functions/v1/instagram-boxapi') and not parsed.query and not parsed.fragment
assert re.fullmatch(r'igb_[A-Za-z0-9_-]{60,128}',token)
request=urllib.request.Request(url,data=json.dumps({'action':'bridge_accounts'}).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
with urllib.request.urlopen(request,timeout=30) as response: accounts=json.load(response)
assert accounts.get('success') is True and len(accounts.get('data',[]))==3,'Expected exactly three granted Studio pages'
assert pathlib.Path('/opt/kalam-design-gateway/kalam-instagram-bridge.py').is_file(),'Deploy the bridge module before enabling it'
module=pathlib.Path('/opt/kalam-design-gateway/kalam-instagram-bridge.py')
ast.parse(values['bridge_source'])
env=pathlib.Path('/etc/kalam-design/taze-instagram.env')
dropin=pathlib.Path('/etc/systemd/system/kalam-design-gateway.service.d/taze-instagram.conf')
backup=pathlib.Path('/opt/kalam-design-gateway/backups')/('instagram-bridge-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S'))
backup.mkdir(parents=True,mode=0o700)
previous={}
for path in [env,dropin,module]:
 previous[path]=path.read_bytes() if path.exists() else None
 if path.exists():shutil.copy2(path,backup/path.name)
try:
 module.write_text(values['bridge_source'],encoding='utf-8');module.chmod(0o644)
 env.parent.mkdir(parents=True,exist_ok=True)
 env.write_text('KALAM_TAZE_INSTAGRAM_URL='+url+'\nKALAM_TAZE_INSTAGRAM_TOKEN='+token+'\n',encoding='utf-8');env.chmod(0o600)
 dropin.parent.mkdir(parents=True,exist_ok=True)
 dropin.write_text('[Service]\nEnvironmentFile=/etc/kalam-design/taze-instagram.env\n',encoding='utf-8');dropin.chmod(0o644)
 subprocess.run(['systemctl','daemon-reload'],check=True)
 subprocess.run(['systemctl','restart','kalam-design-gateway'],check=True)
 for attempt in range(15):
  try:
   with urllib.request.urlopen('http://127.0.0.1:8091/healthz',timeout=3) as response:assert response.status==200
   break
  except Exception:
   if attempt==14:raise
   time.sleep(1)
 subprocess.run(['systemctl','is-active','--quiet','kalam-design-gateway'],check=True)
except Exception:
 for path,old in previous.items():
  if old is None:path.unlink(missing_ok=True)
  else:path.write_bytes(old)
 subprocess.run(['systemctl','daemon-reload'])
 subprocess.run(['systemctl','restart','kalam-design-gateway'])
 raise RuntimeError('Bridge configuration failed; previous settings restored') from None
print('Studio transport configured; gateway healthy; granted pages: '+', '.join(a['username'] for a in accounts['data']))
'''


def main():
    host=os.environ['DEPLOY_HOST']; port=os.environ.get('DEPLOY_PORT','2244'); user=os.environ.get('DEPLOY_USER','root')
    assert host and host[0]!='-' and port.isdigit() and user and '@' not in user
    payload=json.dumps({'url':os.environ['KALAM_TAZE_INSTAGRAM_URL'],'token':os.environ['KALAM_TAZE_INSTAGRAM_TOKEN'],'bridge_source':Path(__file__).with_name('kalam-instagram-bridge.py').read_text(encoding='utf-8')}).encode()
    with tempfile.TemporaryDirectory(prefix='studio-instagram-') as directory:
        key=Path(directory)/'key'; key.write_text(os.environ['KALAM_STUDIO_SSH_KEY']);key.chmod(0o600)
        scan=subprocess.run(['ssh-keyscan','-T','15','-p',port,host],capture_output=True,timeout=25)
        if scan.returncode or not scan.stdout:raise RuntimeError('Could not verify the configured Studio SSH host')
        known=Path(directory)/'known_hosts';known.write_bytes(scan.stdout)
        args=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(known),'-o','ConnectTimeout=20','-i',str(key),'-p',port,user+'@'+host,'python3 -c '+shlex.quote(REMOTE)]
        result=subprocess.run(args,input=payload,capture_output=True,timeout=150)
        if result.returncode:raise RuntimeError('Studio transport configuration failed; inspect the gateway health before retrying')
        print(result.stdout.decode('utf-8').strip())


if __name__=='__main__':
    main()
