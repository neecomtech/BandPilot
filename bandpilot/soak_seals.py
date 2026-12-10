"""Checksummed control rows with a transactional append-only audit chain."""
import hashlib
import json

TABLES=('manifest','progress','launches')
def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'))
def digest(value):return hashlib.sha256(value.encode()).hexdigest()

def initialize(db):
    db.execute('CREATE TABLE row_seals(table_name TEXT,row_id INTEGER,checksum TEXT,PRIMARY KEY(table_name,row_id))')
    db.execute('CREATE TABLE audit(seq INTEGER PRIMARY KEY,table_name TEXT,row_id INTEGER,checksum TEXT,previous TEXT,hash TEXT)')
    for table in TABLES:
        for key,raw in db.execute('SELECT id,payload FROM '+table).fetchall():seal(db,table,key,raw)

def seal(db,table,key,raw):
    previous=db.execute('SELECT seq,hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
    seq=previous[0]+1 if previous else 1;head=previous[1] if previous else '0'*64
    checksum=digest(raw);entry=digest(canonical([seq,table,key,checksum,head]))
    db.execute('INSERT OR REPLACE INTO row_seals VALUES(?,?,?)',(table,key,checksum))
    db.execute('INSERT INTO audit VALUES(?,?,?,?,?,?)',(seq,table,key,checksum,head,entry))

def write(db,table,key,value):
    if table not in TABLES:raise ValueError('Unknown sealed control table')
    raw=canonical(value)
    db.execute('BEGIN IMMEDIATE')
    try:
        db.execute('INSERT OR REPLACE INTO '+table+' VALUES(?,?)',(key,raw))
        seal(db,table,key,raw);db.execute('COMMIT')
    except BaseException:db.execute('ROLLBACK');raise

def verify(db):
    for table in TABLES:
        for key,size in db.execute('SELECT id,length(CAST(payload AS BLOB)) FROM '+table):
            if type(key) is not int or not (key==1 if table!='launches' else 1<=key<=1000) or size is None or size>32*1024*1024:
                raise ValueError('Control row identity/read budget exceeded')
    head='0'*64;latest={};count=0
    for seq,table,key,checksum,previous,entry in db.execute('SELECT * FROM audit ORDER BY seq'):
        count+=1
        if count>1000000 or seq!=count or table not in TABLES or type(key) is not int or not (key==1 if table!='launches' else 1<=key<=1000) or previous!=head or entry!=digest(canonical([seq,table,key,checksum,previous])):
            raise ValueError('Control audit chain mismatch')
        latest[(table,key)]=checksum;head=entry
    actual={}
    for table in TABLES:
        for key,raw in db.execute('SELECT id,payload FROM '+table):actual[(table,key)]=digest(raw)
    sealed={(table,key):value for table,key,value in db.execute('SELECT * FROM row_seals')}
    if actual!=sealed or latest!=sealed:raise ValueError('Control row checksum mismatch')
    return dict(entries=count,head=head)
