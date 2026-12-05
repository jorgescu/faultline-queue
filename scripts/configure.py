"""Generate owner-readable credentials once, without printing or changing existing values."""
from pathlib import Path
import os,secrets
file=Path(__file__).resolve().parents[1]/'.env'
try:
    with os.fdopen(os.open(file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as stream:
        for name in ['DB_BOOTSTRAP_PASSWORD','DB_APP_PASSWORD','ADMIN_TOKEN']:
            stream.write(name+'='+secrets.token_urlsafe(36)+'\n')
    print('Created .env. Keep it private.')
except FileExistsError:print('Using existing .env.')
