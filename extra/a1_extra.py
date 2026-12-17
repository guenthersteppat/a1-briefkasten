"""A1 extra service: tracking, notification prefs, forum, new UI shell.
Runs behind Caddy forward_auth (Authelia). Trusts only Remote-User / Remote-Groups set by Caddy.
Writable state: /var/lib/a1-extra/extra.sqlite. Read-only: approved.sqlite, /etc/a1-extra/*.
"""
import json, os, re, socket, socketserver, sqlite3, sys, datetime, html, time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HOST = 'a1-analytik.sampower.de'
APPROVED = '/var/lib/a1-pilot-data/approved.sqlite'
STATE = Path(os.environ.get('STATE_DIRECTORY', '/var/lib/a1-extra'))
ETC = Path('/etc/a1-extra')
SOCK = '/run/a1-extra/extra.sock'
ROLES = ('a1-admin', 'a1-management', 'a1-advisor', 'a1-qm', 'a1-pilot-reader')
HOLIDAYS = {'2026-12-24', '2026-12-25', '2026-12-26', '2026-12-31', '2027-01-01'}

FUEHRUNG_KEYS = ('gottschalk', 'nottorf', 'frauz', 'steppat', 'guntis')
def is_fuehrung(me):
    if me['role'] == 'a1-admin': return True
    try: um = json.loads((ETC / 'users.json').read_text(encoding='utf-8')).get(me['user'], {})
    except Exception: um = {}
    hay = (me['user'] + ' ' + str(um.get('name') or '')).lower()
    return me['role'] in ('a1-admin', 'a1-management') and any(k in hay for k in FUEHRUNG_KEYS)

LABOR_KEYS = ('buchlij', 'rathje', 'frauz', 'tödter', 'toedter', 'todter', 'steppat', 'guntis')
def is_labor(me):
    if me['role'] == 'a1-admin': return True
    try: um = json.loads((ETC / 'users.json').read_text(encoding='utf-8')).get(me['user'], {})
    except Exception: um = {}
    hay = (me['user'] + ' ' + str(um.get('name') or '')).lower()
    return any(k in hay for k in LABOR_KEYS)
MAN_FELDER = ('kunde', 'kunde_text', 'behaelter', 'art', 'status', 'probenahme', 'eingang', 'berichtsdatum', 'bericht')

def log_abruf(me, what, ref=''):
    try:
        c = db(); c.execute('insert into abruf values(?,?,?,?,?)', (datetime.datetime.now().isoformat(timespec='seconds'), me['user'], me['role'], what, str(ref)[:160])); c.commit(); c.close()
    except Exception: pass

def db():
    c = sqlite3.connect(STATE / 'extra.sqlite', timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript('''
    CREATE TABLE IF NOT EXISTS prefs(user TEXT PRIMARY KEY, data TEXT NOT NULL, updated TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS forum(id INTEGER PRIMARY KEY, title TEXT NOT NULL, descr TEXT, created_by TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS topic(id INTEGER PRIMARY KEY, forum_id INTEGER NOT NULL, title TEXT NOT NULL, created_by TEXT, created TEXT, last TEXT);
    CREATE TABLE IF NOT EXISTS post(id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL, body TEXT NOT NULL, created_by TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS handed(user TEXT PRIMARY KEY, by TEXT, at TEXT);
    CREATE TABLE IF NOT EXISTS abruf(ts TEXT, user TEXT, role TEXT, what TEXT, ref TEXT);
    CREATE TABLE IF NOT EXISTS manuell(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, probe TEXT, art TEXT, feld TEXT, wert TEXT, einheit TEXT, labor TEXT, grund TEXT, status TEXT DEFAULT 'entwurf', freigabe_user TEXT, freigabe_ts TEXT);
    CREATE TABLE IF NOT EXISTS befund(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, probe TEXT, status TEXT, kommentar TEXT);
    CREATE TABLE IF NOT EXISTS anfrage(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, probe TEXT, typ TEXT, text TEXT, status TEXT DEFAULT 'offen', erledigt_user TEXT, erledigt_ts TEXT);
    CREATE TABLE IF NOT EXISTS erreich_regel(user TEXT PRIMARY KEY, regel TEXT, telefon TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS erreich_ausn(id INTEGER PRIMARY KEY, user TEXT, von TEXT, bis TEXT, art TEXT, zeit_von TEXT, zeit_bis TEXT, notiz TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS archiv_freigabe(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, scope_typ TEXT, scope TEXT, notiz TEXT, status TEXT DEFAULT 'vorgeschlagen', freigabe_user TEXT, freigabe_ts TEXT);
    CREATE TABLE IF NOT EXISTS share(id INTEGER PRIMARY KEY, ts TEXT, von TEXT, an TEXT, probe TEXT, ref TEXT, notiz TEXT, gelesen INTEGER DEFAULT 0);
    ''')
    if c.execute('select count(*) from forum').fetchone()[0] == 0:
        now = datetime.datetime.now().isoformat(timespec='seconds')
        c.execute("insert into forum(title,descr,created_by,created) values(?,?,?,?)", ('Allgemein', 'Austausch rund um Analysen, Kunden und das Portal', 'guntis', now))
        c.execute("insert into forum(title,descr,created_by,created) values(?,?,?,?)", ('Ideen fürs Portal', 'Was fehlt dir? Was nervt? Was wäre cool?', 'guntis', now))
        c.commit()
    return c

def ro_approved():
    c = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return c

def workdays_since(d):
    try:
        start = datetime.date.fromisoformat(d)
    except Exception:
        return None
    today = datetime.date.today(); n = 0; x = start
    while x < today:
        x += datetime.timedelta(days=1)
        if x.weekday() < 5 and x.isoformat() not in HOLIDAYS:
            n += 1
    return n

_track_cache = {'mtime': None, 'data': None}
def tracking_data():
    p = ETC / 'tracking.json'
    try:
        m = p.stat().st_mtime
    except OSError:
        return {'proben': [], 'quelle': 'keine Daten'}
    if _track_cache['mtime'] != m:
        _track_cache['data'] = json.loads(p.read_text(encoding='utf-8'))
        _track_cache['mtime'] = m
    return _track_cache['data']

_om_cache = {'t': 0, 'v': None}
def owner_maps():
    import time as _t
    if _om_cache['v'] is not None and _t.time() - _om_cache['t'] < 120:
        return _om_cache['v']
    v = _owner_maps()
    _om_cache.update(t=_t.time(), v=v)
    return v

# Gemeinsam betreute Kunden: kein eigener Benutzer, Kunde gehört beiden Betreuern
MULTI_OWNER = {'stemmann-ropers': ('daniel-stemmann', 'philipp-ropers')}

def _owner_maps():
    c = ro_approved()
    try:
        own = {r['customer_key']: (r['owner_id'], r['owner_label']) for r in c.execute('select customer_key,owner_id,owner_label from pilot_customer_owner')}
        lab = {r['customer_key']: r['label'] for r in c.execute('select customer_key,label from customer')}
        elig = {}
        for r in c.execute('select external_sample_id,source_id,sample_id,laboratory from pilot_eligible_sample'):
            elig[r['external_sample_id']] = (r['source_id'], r['sample_id'], r['laboratory'])
        owners = sorted({(r['owner_id'], r['owner_label']) for r in c.execute('select distinct owner_id,owner_label from pilot_customer_owner')}, key=lambda x: x[1] or '')
    finally:
        c.close()
    owners = [o for o in owners if o[0] not in MULTI_OWNER]
    return own, lab, elig, owners

# ---- Serverseitige Leserechte (17.12.): Vertriebler sehen nur eigene + an sie geteilte Proben ----
def _um(user):
    try: return json.loads((ETC / 'users.json').read_text(encoding='utf-8')).get(user, {}) or {}
    except Exception: return {}

def scope_owner(me):
    """None = darf alles sehen; sonst Betreuer-ID (oder '__keiner__')."""
    um = _um(me['user'])
    if is_labor(me) or is_fuehrung(me): return None
    if me['role'] in ('a1-admin', 'a1-management') and me['user'] not in ('jennifer.bunk', 'jochen.blinn') and um.get('search', True): return None
    if not um.get('owner_id') and um.get('search') is not False and um: return None  # Generalnutzer ohne Betreuer-Zuordnung (z. B. Nottorf, Wiens, Boehmer)
    return um.get('owner_id') or '__keiner__'

def owner_of_customer(k):
    own, lab, elig, owners_list = owner_maps(); o = own.get(k, (None, None))[0]
    if o is None:
        for fn in ('kunden_betreuer_crm.json', 'kunden_betreuer.json'):
            try:
                kb = json.loads((ETC / fn).read_text(encoding='utf-8'))
                if str(k) in kb: return kb[str(k)]
            except Exception: pass
    return o

def shared_probes(me):
    um = _um(me['user']); mine = {me['user'], str(um.get('owner_id') or '')} - {''}
    try:
        c = db(); r = {x['probe'] for x in c.execute('select * from share') if x['an'] in mine}; c.close(); return r
    except Exception: return set()

def sicht_owners(sc):
    """Eigener Betreuer + gegenseitige Sichtfreigaben (ETC/sichtfreigaben.json: {betreuer: [darf zusätzlich sehen]})."""
    try: sf = json.loads((ETC / 'sichtfreigaben.json').read_text(encoding='utf-8'))
    except Exception: sf = {}
    return [sc] + [o for o in (sf.get(sc) or []) if o != sc]

def tracking_scoped(sc):
    out = None; seen = set()
    for o in sicht_owners(sc):
        t = build_tracking(o)
        if out is None: out = t; seen = {x['probe'] for x in t['proben']}
        else:
            add = [x for x in t['proben'] if x['probe'] not in seen]; out['proben'] += add; seen |= {x['probe'] for x in add}
    return out

def probe_allowed(me, probe):
    sc = scope_owner(me)
    if sc is None: return True
    if probe in shared_probes(me): return True
    return any(x.get('probe') == probe for x in tracking_scoped(sc)['proben'])

def customer_allowed(me, k):
    sc = scope_owner(me)
    if sc is None: return True
    o = owner_of_customer(k)
    return bool(o) and any(x in MULTI_OWNER.get(o, (o,)) for x in sicht_owners(sc))


def _db_sample_ok(me, sid, sample, lab):
    try:
        c = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True); c.row_factory = sqlite3.Row
        r = c.execute('select customer_key from pilot_eligible_sample where source_id=? and sample_id=? and laboratory=?', (sid, sample, lab)).fetchone(); c.close()
    except Exception: return False
    return bool(r) and customer_allowed(me, r['customer_key'])


def pdf_name(item, prefix=''):
    """Dateiname mit Kundenname vorn: <Kunde>_<KdNr>_<Behälter>_<Probe>.pdf"""
    nm = owner_maps()[1].get(item.get('kunde')) or re.sub(r'^\s*\d+\s*', '', str(item.get('kunde_text') or ''))
    t = '_'.join(x for x in (prefix, str(nm), str(item.get('kunde') or ''), str(item.get('behaelter') or ''), str(item.get('probe') or '')) if x and x != 'None')
    for a, b in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('Ä', 'Ae'), ('Ö', 'Oe'), ('Ü', 'Ue'), ('ß', 'ss')): t = t.replace(a, b)
    t = re.sub(r'[^A-Za-z0-9._-]+', '_', t).strip('_')
    return (re.sub(r'_+', '_', t)[:120] or 'SaM-Auswertung') + '.pdf'

def build_tracking(owner_filter):
    t = tracking_data(); own, lab, elig, owners_list = owner_maps(); out = []
    kb = {}
    for fn in ('kunden_betreuer_crm.json', 'kunden_betreuer.json'):
        try: kb.update(json.loads((ETC / fn).read_text(encoding='utf-8')))
        except Exception: pass
    man = {}
    try:
        c0 = db()
        for r in c0.execute("select * from manuell where status='freigegeben' order by freigabe_ts"): man.setdefault(r['probe'], []).append(dict(r))
        c0.close()
    except Exception: pass
    for s in t.get('proben', []):
        if s.get('probe') in man:
            s = json.loads(json.dumps(s)); s['manuell'] = []
            for r in man[s['probe']]:
                if r['art'] == 'wert':
                    s.setdefault('kw', {}); s['kw'][r['feld']] = [r['wert'], r['einheit'] or '']
                    s['werte_labor'] = s.get('werte_labor') or r['labor'] or s.get('labor')
                elif r['feld'] in MAN_FELDER: s[r['feld']] = r['wert']
                s['manuell'].append({'feld': r['feld'], 'wert': r['wert'], 'von': r['user'], 'frei': r['freigabe_user'], 'grund': r['grund']})
        k = s.get('kunde'); o = own.get(k, (None, None))
        if o[0] is None and str(k) in kb:
            o = (kb[str(k)], next((b for a, b in owners_list if a == kb[str(k)]), kb[str(k)]))
        if s.get('betreuer_override'):
            o = (s['betreuer_override'], next((b for a, b in owners_list if a == s['betreuer_override']), s['betreuer_override']))
        if owner_filter and owner_filter not in MULTI_OWNER.get(o[0], (o[0],)):
            continue
        if o[0] in MULTI_OWNER: o = ('+'.join(MULTI_OWNER[o[0]]), 'Daniel Stemmann / Philipp Ropers')
        st = s.get('status'); e = elig.get(s.get('probe'))
        if e or s.get('kw'): stage = 5
        elif st == 'freigegeben': stage = 4
        elif st == 'in Bearbeitung': stage = 3
        elif st == 'angemeldet': stage = 1
        else: stage = 2
        wd = workdays_since(s.get('eingang')) if stage < 4 else None
        out.append({**s, 'kunde_name': lab.get(k) or s.get('kunde_text'), 'betreuer_id': o[0], 'betreuer': o[1], 'stufe': stage,
                    'werktage': wd, 'nachfassen': bool(wd is not None and wd > 6),
                    'portal': {'id': e[0], 'sample': e[1], 'lab': e[2]} if e else None})
    bestand = {}
    try:
        c = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True)
        bestand['freigegeben'] = c.execute('select count(*) from pilot_eligible_sample').fetchone()[0]; c.close()
    except Exception: pass
    try:
        import glob
        sn = (['/var/lib/a1-archiv/archiv.sqlite'] if os.path.exists('/var/lib/a1-archiv/archiv.sqlite') else sorted(glob.glob('/srv/a1drop/incoming/*.sqlite'), key=os.path.getmtime))
        if sn:
            c = sqlite3.connect('file:' + sn[-1] + '?mode=ro&immutable=1', uri=True)
            bestand['archiv'] = c.execute('select count(*) from sample').fetchone()[0]; c.close()
    except Exception: pass
    return {'quelle': t.get('quelle'), 'erstellt': t.get('erstellt'), 'proben': out, 'bestand': bestand, 'versand_ab': t.get('versand_ab'), 'versand_stand': t.get('versand_stand')}

def kw_mem(item, any_lab=False):
    sys.path.insert(0, '/opt/a1-extra'); import a1_v5pdf
    m = sqlite3.connect(':memory:'); m.row_factory = sqlite3.Row
    m.execute('create table pilot_eligible_sample(source_id,sample_id,laboratory,external_sample_id,sampled_at,report_date,sampling_point_id,label,customer_key,sample_label,point_label,matrix,kind,source_report_no)')
    m.execute('create table result(parameter_raw,raw,unit_raw,basis,method,sample_id,source_document_id,release_status)')
    for x in tracking_data().get('proben', []):
        if not x.get('kw'): continue
        pn = x['probe']; lbl = owner_maps()[1].get(x.get('kunde')) or x.get('kunde_text') or ''
        lb = x.get('werte_labor') or 'K&W'
        m.execute('insert into pilot_eligible_sample values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', ('D' + pn, pn, lb, pn, x.get('probenahme') or x.get('eingang'), x.get('berichtsdatum'), str(x.get('kunde')) + '-' + str(x.get('behaelter')), lbl, x.get('kunde') or '', x.get('behaelter'), x.get('behaelter'), x.get('art') if x.get('art') and x.get('art') != 'Gärprobe' else 'Gärprobe', 'F', x.get('bericht') or ('K&W/NESLab ' + pn)))
        for k, (v, u) in x['kw'].items():
            m.execute('insert into result values(?,?,?,?,?,?,?,?)', (k, v, u, 'OS', lb, pn, 'D' + pn, 'released'))
    # Verlauf: gleiche Kundennummer + gleicher Behälter, gleiches Labor, aus der Portal-Datenbank ergänzen
    def nb(x):
        x = re.sub(r'f\d{5}', '', str(x or '').lower()); x = re.sub(r'\(.*?\)', '', x)
        x = x.replace('hauptfermenter', 'hf').replace('nachgärer', 'ng').replace('fermenter', 'f').replace('digestor', 'd')
        x = re.sub(r'^s?\d{5}', '', x); return re.sub(r'[^a-z0-9]', '', x)
    key = nb(item.get('behaelter')); lbm = item.get('werte_labor') or 'K&W'
    for x in tracking_data().get('proben', []):
        if x.get('kw') and str(x.get('kunde')) == str(item.get('kunde')) and nb(x.get('behaelter')) == key:
            m.execute('update pilot_eligible_sample set sampling_point_id=? where sample_id=?', ('HIST-' + key, x['probe']))
    if (lbm == 'ALS' or any_lab) and key:
        c2 = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True); c2.row_factory = sqlite3.Row
        try:
            for r in c2.execute("select * from pilot_eligible_sample where customer_key=? and laboratory='ALS'", (str(item.get('kunde')),)).fetchall():
                if nb(r['point_label'] or r['sample_label']) != key: continue
                sid = 'DB' + str(r['sample_id'])
                m.execute('insert into pilot_eligible_sample values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', ('D' + sid, sid, 'ALS', r['external_sample_id'], r['sampled_at'], r['report_date'], 'HIST-' + key, r['label'], r['customer_key'], r['sample_label'], r['point_label'], 'Gärprobe', 'F', r['source_report_no']))
                for q in c2.execute("select parameter_raw,raw,unit_raw,basis,method from result where sample_id=? and source_document_id=? and release_status='released'", (r['sample_id'], r['source_id'])):
                    m.execute('insert into result values(?,?,?,?,?,?,?,?)', (q['parameter_raw'], q['raw'], q['unit_raw'], q['basis'], q['method'], sid, 'D' + sid, 'released'))
        finally: c2.close()
    # Historie anderer Labore (z. B. BO) aus historie.json – je Zeile mit Labor gekennzeichnet, nicht umgerechnet
    try: H = json.loads((ETC / 'historie.json').read_text(encoding='utf-8'))
    except Exception: H = []
    keys = {key, key.replace('hf', 'f')}
    for h in H:
        if str(h.get('kunde')) != str(item.get('kunde')): continue
        hk = nb(h.get('stelle'))
        if hk not in keys and hk.replace('hf', 'f') not in keys: continue
        sid = 'H' + str(h['id'])
        if not m.execute('select 1 from pilot_eligible_sample where sample_id=?', (sid,)).fetchone():
            m.execute('insert into pilot_eligible_sample values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', ('D' + sid, sid, h.get('labor') or '?', h.get('probe') or '–', h.get('datum'), h.get('datum'), 'HIST-' + key, '', h.get('kunde'), h.get('stelle'), h.get('stelle'), 'Gärprobe', 'F', h.get('bericht') or ''))
        m.execute('insert into result values(?,?,?,?,?,?,?,?)', (h['param'], h['wert'], h.get('einheit') or '', h.get('bezug') or '', '', sid, 'D' + sid, 'released'))
    return m, lbm, a1_v5pdf


def nbk(x):
    x = re.sub(r'f\d{5}', '', str(x or '').lower()); x = re.sub(r'\(.*?\)', '', x)
    x = x.replace('hauptfermenter', 'hf').replace('nachgärer', 'ng').replace('nachgaerer', 'ng').replace('fermenter', 'f').replace('digestor', 'd')
    x = re.sub(r'^s?\d{5}', '', x.strip()); return re.sub(r'[^a-z0-9]', '', x)


def archiv_frei_set():
    try:
        c = db(); rows = c.execute("select scope_typ, scope from archiv_freigabe where status='freigegeben'").fetchall(); c.close()
        return {(r['scope_typ'], r['scope']) for r in rows}
    except Exception: return set()

def archiv_ist_frei(fs, ck, dt):
    y = str(dt or '?')[:4]
    return ('kunde', str(ck)) in fs or ('kunde_jahr', f'{ck}|{y}') in fs

_AOV = {'t': 0, 'data': None}
def _ajahr(*vals):
    for v in vals:
        v = str(v or '')
        m = re.search(r'(?<!\d)(20[12]\d|2030)(?!\d)', v) or re.search(r'\b\d{1,2}\.\d{1,2}\.(\d{2})\b', v)
        if m:
            y = m.group(1); return y if len(y) == 4 else '20' + y
        m = re.search(r'CAL(\d\d)-', v)
        if m: return '20' + m.group(1)
    return '?'

def archiv_uebersicht():
    import glob
    if _AOV['data'] is not None and time.time() - _AOV['t'] < 3600: return _AOV['data']
    snaps = (['/var/lib/a1-archiv/archiv.sqlite'] if os.path.exists('/var/lib/a1-archiv/archiv.sqlite') else sorted(glob.glob('/srv/a1drop/incoming/*.sqlite'), key=os.path.getmtime))
    if not snaps: return {}
    s = sqlite3.connect('file:' + snaps[-1] + '?mode=ro&immutable=1', uri=True); s.row_factory = sqlite3.Row
    out = {}; J = {}
    for r in s.execute("select sm.sample_id sid, d.customer_key ck, d.report_date rd, sm.sampled_at sa, d.sampled_at dsa, d.name dn, d.source_report_no rn from sample sm join document d on d.source_id=sm.source_document_id"):
        ck = str(r['ck'] or '')
        if not ck: continue
        y = _ajahr(r['rd'], r['dsa'], r['rn'], r['dn'], r['sa'])
        out.setdefault(ck, {}); out[ck][y] = out[ck].get(y, 0) + 1; J[r['sid']] = y
    s.close(); _AOV.update(t=time.time(), data=out, jahr=J); return out

def archiv_stichprobe(ck, jahr, n=5):
    import glob
    snaps = (['/var/lib/a1-archiv/archiv.sqlite'] if os.path.exists('/var/lib/a1-archiv/archiv.sqlite') else sorted(glob.glob('/srv/a1drop/incoming/*.sqlite'), key=os.path.getmtime))
    if not snaps: return []
    s = sqlite3.connect('file:' + snaps[-1] + '?mode=ro&immutable=1', uri=True); s.row_factory = sqlite3.Row
    rc = [r[1] for r in s.execute('pragma table_info(result)')]
    q = "select sm.sample_id sid, sm.source_document_id doc, d.sample_label sl, sm.external_sample_id ex, d.report_date rd, d.family fam, d.name dn from sample sm join document d on d.source_id=sm.source_document_id where d.customer_key=?"
    par = [ck]
    archiv_uebersicht(); J = _AOV.get('jahr') or {}
    q += " order by random()"
    out = []
    for r in s.execute(q, par):
        if jahr and J.get(r['sid'], '?') != jahr: continue
        if len(out) >= n: break
        if 'source_document_id' in rc: w = s.execute('select parameter_raw,raw,unit_raw from result where sample_id=? and source_document_id=? limit 40', (r['sid'], r['doc'])).fetchall()
        else: w = s.execute('select parameter_raw,raw,unit_raw from result where sample_id=? limit 40', (r['sid'],)).fetchall()
        out.append({'probe': r['ex'], 'stelle': r['sl'], 'datum': r['rd'], 'labor': r['fam'], 'dokument': r['dn'], 'werte': [{'p': x['parameter_raw'], 'v': x['raw'], 'u': x['unit_raw'] or ''} for x in w]})
    s.close(); return out

_ARCH = {'t': 0, 'idx': None}
def archive_rows(kunde, stelle, have):
    """Archiv-Snapshot (nicht freigegeben) – nur interne Verlaufsansicht, nie im Kunden-PDF."""
    import glob
    try:
        snaps = (['/var/lib/a1-archiv/archiv.sqlite'] if os.path.exists('/var/lib/a1-archiv/archiv.sqlite') else sorted(glob.glob('/srv/a1drop/incoming/*.sqlite'), key=os.path.getmtime))
        if not snaps: return []
        if _ARCH['idx'] is None or time.time() - _ARCH['t'] > 3600:
            s = sqlite3.connect('file:' + snaps[-1] + '?mode=ro&immutable=1', uri=True); s.row_factory = sqlite3.Row
            rcols = [r[1] for r in s.execute('pragma table_info(result)')]
            idx = {}
            for r in s.execute("select sm.sample_id sid, sm.source_document_id doc, d.customer_key ck, d.sample_label sl, sm.external_sample_id ex, coalesce(sm.sampled_at,d.sampled_at,d.report_date) dt, d.family fam from sample sm join document d on d.source_id=sm.source_document_id"):
                idx.setdefault((str(r['ck']), nbk(r['sl'])), []).append(dict(r))
            _ARCH.update(t=time.time(), idx=idx, snap=snaps[-1], rcols=rcols)
        rows = _ARCH['idx'].get((str(kunde), nbk(stelle)), [])
        rows = [r for r in rows if r['ex'] not in have]
        rows.sort(key=lambda r: r['dt'] or '', reverse=True)
        if not rows: return []
        s = sqlite3.connect('file:' + _ARCH['snap'] + '?mode=ro&immutable=1', uri=True); s.row_factory = sqlite3.Row
        rc = _ARCH['rcols']; out = []; fs = archiv_frei_set()
        try:
            for r in rows[:15]:
                if 'sample_id' in rc and 'source_document_id' in rc:
                    q = s.execute('select parameter_raw,raw,unit_raw from result where sample_id=? and source_document_id=?', (r['sid'], r['doc']))
                elif 'sample_id' in rc:
                    q = s.execute('select parameter_raw,raw,unit_raw from result where sample_id=?', (r['sid'],))
                else: continue
                w = [{'p': x['parameter_raw'], 'v': x['raw'], 'u': x['unit_raw'] or ''} for x in q]
                if w:
                    if not _AOV.get('jahr'): archiv_uebersicht()
                    frei = archiv_ist_frei(fs, kunde, (_AOV.get('jahr') or {}).get(r['sid']) or _ajahr(r['dt']))
                    out.append({'datum': r['dt'], 'labor': (r['fam'] or 'Archiv') + (' · Archiv (Labor-freigegeben)' if frei else ' · Archiv (ungeprüft)'), 'probe': r['ex'], 'archiv': not frei, 'archiv_frei': frei, 'werte': w})
        finally: s.close()
        return out
    except Exception as e:
        return []

APP_HTML = ETC / 'app.html'
CLASSIC_HTML = ETC / 'classic.html'

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body=b'', ctype='application/json; charset=utf-8'):
        if isinstance(body, (dict, list)): body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str): body = body.encode()
        gz = len(body) > 2048 and 'gzip' in (self.headers.get('Accept-Encoding') or '') and self.command != 'HEAD'
        if gz:
            import gzip as _gz; body = _gz.compress(body, 5)
        self.send_response(code)
        self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(body)))
        if gz: self.send_header('Content-Encoding', 'gzip'); self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Cache-Control', 'private, no-store'); self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD': self.wfile.write(body)
    def ident(self):
        u = self.headers.get_all('Remote-User') or []; g = self.headers.get_all('Remote-Groups') or []
        if len(u) != 1 or not re.fullmatch(r'[A-Za-z0-9._@-]{1,128}', u[0]): return None
        groups = [x.strip() for x in (g[0] if g else '').split(',')]
        roles = [x for x in groups if x in ROLES]
        return {'user': u[0], 'role': roles[0] if roles else 'a1-pilot-reader'}
    def body_json(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n > 200000: raise ValueError('too large')
        return json.loads(self.rfile.read(n) or b'{}')
    def do_HEAD(self): self.do_GET()
    def do_GET(self):
        me = self.ident()
        if not me: return self.send(403, {'error': 'forbidden'})
        u = urlparse(self.path); q = parse_qs(u.query); p = u.path
        g = lambda k: (q.get(k, [''])[0] or '')[:200]
        LOGW = {'/': 'Portal geöffnet', '/index.html': 'Portal geöffnet', '/x/api/pdf': 'PDF-Bericht', '/x/api/kwpdf': 'PDF-Auswertung', '/x/api/attest': 'Futterattest geöffnet', '/x/api/verlauf': 'Verlauf angesehen', '/klassisch': 'Klassische Ansicht'}
        if p in LOGW: log_abruf(me, LOGW[p], g('probe') or g('sample') or '')
        if p == '/x/api/hit': log_abruf(me, g('w') or 'Ansicht', g('k')); return self.send(200, {'ok': True})
        try:
            if p == '/x/api/manuell':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                c = db(); rows = [dict(r) for r in c.execute('select * from manuell order by ts desc limit 500')]; c.close()
                return self.send(200, {'eintraege': rows, 'ich': me['user']})
            if p == '/x/api/erreich':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                try: um = json.loads((ETC / 'users.json').read_text(encoding='utf-8'))
                except Exception: um = {}
                team = []
                for u, v in um.items():
                    if not isinstance(v, dict): continue
                    hay = (u + ' ' + str(v.get('name') or '')).lower()
                    if any(k in hay for k in LABOR_KEYS): team.append({'id': u, 'name': v.get('name') or u})
                if me['user'] not in [t['id'] for t in team]: team.append({'id': me['user'], 'name': (um.get(me['user'], {}) or {}).get('name') or me['user']})
                c = db()
                regeln = {r['user']: {'regel': json.loads(r['regel'] or '{}'), 'telefon': r['telefon'], 'ts': r['ts']} for r in c.execute('select * from erreich_regel')}
                heute = datetime.date.today().isoformat()
                ausn = [dict(r) for r in c.execute('select * from erreich_ausn where bis>=? order by von', (heute,))]; c.close()
                return self.send(200, {'team': sorted(team, key=lambda x: x['name']), 'regeln': regeln, 'ausnahmen': ausn, 'ich': me['user']})
            if p == '/x/api/ms-login':
                if not (me['role'] == 'a1-admin' and is_fuehrung(me)): return self.send(403, {'error': 'nur Admin'})
                f = STATE / 'ms_login.json'
                try: d = json.loads(f.read_text(encoding='utf-8'))
                except Exception: d = {}
                return self.send(200, {'tenant': d.get('tenant', ''), 'client_id': d.get('client_id', ''), 'secret_gesetzt': bool(d.get('secret')), 'stand': d.get('ts', '')})
            if p == '/x/api/archiv/uebersicht':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                ov = archiv_uebersicht()
                c = db(); fr = [dict(r) for r in c.execute('select * from archiv_freigabe order by ts desc limit 500')]; c.close()
                try: names = json.loads((ETC / 'kundennamen.json').read_text(encoding='utf-8'))
                except Exception: names = {}
                kunden = sorted(({'kunde': k, 'name': names.get(k, ''), 'jahre': v, 'summe': sum(v.values())} for k, v in ov.items()), key=lambda x: -x['summe'])
                return self.send(200, {'kunden': kunden, 'freigaben': fr, 'ich': me['user']})
            if p == '/x/api/archiv/stichprobe':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                log_abruf(me, 'Archiv-Stichprobe', g('kunde') + ' ' + g('jahr'))
                return self.send(200, {'proben': archiv_stichprobe(g('kunde'), g('jahr'))})
            if p == '/x/api/befunde':
                c = db(); rows = [dict(r) for r in c.execute('select * from befund order by ts')]; c.close()
                last = {}
                for r in rows: last.setdefault(r['probe'], []).append(r)
                sc = scope_owner(me)
                if sc is not None:
                    ok = {x['probe'] for x in tracking_scoped(sc)['proben']} | shared_probes(me); last = {k: v for k, v in last.items() if k in ok}
                return self.send(200, {'befunde': last})
            if p == '/x/api/anfragen':
                c = db(); rows = [dict(r) for r in c.execute('select * from anfrage order by ts desc limit 300')]; c.close()
                if not is_labor(me): rows = [r for r in rows if r['user'] == me['user']]
                return self.send(200, {'anfragen': rows})
            if p == '/x/api/shares':
                try: um = json.loads((ETC / 'users.json').read_text(encoding='utf-8'))
                except Exception: um = {}
                mine = {me['user'], str((um.get(me['user'], {}) or {}).get('owner_id') or '')} - {''}
                c = db(); rows = [dict(r) for r in c.execute('select * from share order by ts desc limit 500')]; c.close()
                nm = lambda u: (um.get(u, {}) or {}).get('name') or u
                inn = [dict(r, von_name=nm(r['von'])) for r in rows if r['an'] in mine]
                out = [dict(r, an_name=r['an']) for r in rows if r['von'] == me['user']]
                users = sorted([{'id': u, 'name': v.get('name') or u} for u, v in um.items() if isinstance(v, dict)], key=lambda x: x['name'])
                return self.send(200, {'an_mich': inn, 'von_mir': out, 'kollegen': users})
            if p == '/x/api/abrufe':
                if not is_fuehrung(me): return self.send(403, {'error': 'nur Führung'})
                c = db(); rows = [dict(r) for r in c.execute('select * from abruf order by ts desc limit 3000')]; c.close()
                try: um = json.loads((ETC / 'users.json').read_text(encoding='utf-8'))
                except Exception: um = {}
                for r in rows: r['name'] = (um.get(r['user'], {}) or {}).get('name') or r['user']
                return self.send(200, {'abrufe': rows})
            if p in ('/', '/index.html'):
                return self.send(200, APP_HTML.read_bytes(), 'text/html; charset=utf-8')
            if p == '/klassisch':
                return self.send(200, CLASSIC_HTML.read_bytes(), 'text/html; charset=utf-8')
            if p.startswith('/x/static/'):
                name = p.rsplit('/', 1)[-1]
                f = ETC / 'static' / name
                if re.fullmatch(r'[A-Za-z0-9._-]+', name) and f.is_file():
                    ct = {'png': 'image/png', 'svg': 'image/svg+xml', 'ico': 'image/x-icon', 'css': 'text/css', 'js': 'text/javascript', 'webmanifest': 'application/manifest+json', 'json': 'application/json'}.get(name.rsplit('.', 1)[-1], 'application/octet-stream')
                    return self.send(200, f.read_bytes(), ct)
                return self.send(404, {'error': 'not found'})
            if p == '/x/api/me':
                c = db(); pr = c.execute('select data from prefs where user=?', (me['user'],)).fetchone()
                prefs = json.loads(pr['data']) if pr else {}
                try: um = json.loads((ETC / 'users.json').read_text(encoding='utf-8')).get(me['user'], {})
                except Exception: um = {}
                if um.get('owner_id') and not prefs.get('betreuer_id'): prefs['betreuer_id'] = um['owner_id']
                search = me['role'] in ('a1-admin', 'a1-management') and me['user'] not in ('jennifer.bunk', 'jochen.blinn') and um.get('search', True)
                return self.send(200, {**me, 'prefs': prefs, 'search': search, 'name': um.get('name'), 'betreuer': bool(um.get('owner_id')), 'fuehrung': is_fuehrung(me), 'labor': is_labor(me)})
            if p == '/x/api/pdf':
                if scope_owner(me) is not None and not _db_sample_ok(me, g('id'), g('sample'), g('lab') or 'ALS'): return self.send(403, {'error': 'keine Berechtigung'})
                lab = g('lab') or 'ALS'
                if lab not in ('ALS', 'K&W') or not g('id') or not g('sample'): return self.send(400, {'error': 'scope'})
                code = '/run/a1-pilot-release/code'
                if code not in sys.path: sys.path.insert(0, code)
                import pilot_scope, pilot_customer_pdf
                c = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True); c.row_factory = sqlite3.Row
                try:
                    if g('format') == 'einzel':
                        out, _url, _ok = pilot_scope.detail(c, g('id'), g('sample'), lab, '')
                        pdf = pilot_customer_pdf.render_pdf(out) if out else None
                    else:
                        sys.path.insert(0, '/opt/a1-extra')
                        import a1_v5pdf
                        pdf = a1_v5pdf.render(c, g('id'), g('sample'), lab)
                        out = {'document': {'external_sample_id': g('sample')}}
                        r = c.execute('select external_sample_id from pilot_eligible_sample where source_id=? and sample_id=?', (g('id'), g('sample'))).fetchone()
                        if r: out['document']['external_sample_id'] = r[0]
                finally: c.close()
                if not pdf: return self.send(404, {'error': 'nicht gefunden'})
                self.send_response(200)
                self.send_header('Content-Type', 'application/pdf'); self.send_header('Content-Length', str(len(pdf)))
                fn = re.sub(r'[^A-Za-z0-9._-]', '_', 'A1_' + str(out['document'].get('external_sample_id') or g('sample')))[:80] + '.pdf'
                self.send_header('Content-Disposition', 'inline; filename="' + fn + '"')
                self.send_header('Cache-Control', 'private, no-store'); self.end_headers()
                if self.command != 'HEAD': self.wfile.write(pdf)
                return
            if p == '/x/api/attest':
                if not probe_allowed(me, g('probe')): return self.send(403, {'error': 'keine Berechtigung für diese Probe'})
                item = next((x for x in tracking_data().get('proben', []) if x.get('attest') and x.get('probe') == g('probe')), None)
                f = (ETC / 'atteste' / (re.sub(r'[^0-9]', '', str(item.get('attest'))) + '.pdf')) if item else None
                if not f or not f.is_file(): return self.send(404, {'error': 'Attest nicht gefunden'})
                pdf = f.read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', 'application/pdf'); self.send_header('Content-Length', str(len(pdf)))
                self.send_header('Content-Disposition', 'inline; filename="' + pdf_name(dict(item, behaelter=''), 'Futterattest') + '"')
                self.send_header('Cache-Control', 'private, no-store'); self.end_headers()
                if self.command != 'HEAD': self.wfile.write(pdf)
                return
            if p == '/x/api/kwpdf':
                if not probe_allowed(me, g('probe')): return self.send(403, {'error': 'keine Berechtigung für diese Probe'})
                item = next((x for x in tracking_data().get('proben', []) if x.get('kw') and x.get('probe') == g('probe')), None)
                if not item: return self.send(404, {'error': 'nicht gefunden'})
                m, lbm, a1_v5pdf = kw_mem(item)
                a1_v5pdf.HIST_ANY_LAB = True
                try: pdf = a1_v5pdf.render(m, 'D' + item['probe'], item['probe'], lbm)
                finally: a1_v5pdf.HIST_ANY_LAB = False
                self.send_response(200)
                self.send_header('Content-Type', 'application/pdf'); self.send_header('Content-Length', str(len(pdf)))
                self.send_header('Content-Disposition', 'inline; filename="' + pdf_name(item) + '"')
                self.send_header('Cache-Control', 'private, no-store'); self.end_headers()
                if self.command != 'HEAD': self.wfile.write(pdf)
                return
            if p == '/x/api/verlauf':
                if g('probe') and not probe_allowed(me, g('probe')): return self.send(403, {'error': 'keine Berechtigung'})
                if g('sample') and scope_owner(me) is not None and not _db_sample_ok(me, g('id'), g('sample'), g('lab') or 'ALS'): return self.send(403, {'error': 'keine Berechtigung'})
                sys.path.insert(0, '/opt/a1-extra'); import a1_v5pdf
                out = []
                def pack(db, r, lab):
                    return {'datum': r.get('sampled_at') or r.get('report_date'), 'labor': r.get('laboratory') or lab, 'probe': r.get('external_sample_id'),
                            'werte': [{'p': q['parameter_raw'], 'v': q['raw'], 'u': q['unit_raw'] or ''} for q in a1_v5pdf.results(db, r['sample_id'], r['source_id'])]}
                if g('probe'):
                    item = next((x for x in tracking_data().get('proben', []) if x.get('kw') and x.get('probe') == g('probe')), None)
                    if not item: return self.send(404, {'error': 'nicht gefunden'})
                    m, lbm, _ = kw_mem(item, any_lab=True)
                    doc = dict(m.execute('select * from pilot_eligible_sample where sample_id=?', (item['probe'],)).fetchone())
                    a1_v5pdf.HIST_ANY_LAB = True
                    try: rows = a1_v5pdf.history(m, doc, lbm, 12)
                    finally: a1_v5pdf.HIST_ANY_LAB = False
                    out = [pack(m, doc, lbm)] + [pack(m, dict(r), lbm) for r in rows]
                    out += archive_rows(item.get('kunde'), item.get('behaelter'), {o['probe'] for o in out})
                else:
                    lab = g('lab') or 'ALS'
                    c = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True); c.row_factory = sqlite3.Row
                    try:
                        row = c.execute('select * from pilot_eligible_sample where source_id=? and sample_id=? and laboratory=?', (g('id'), g('sample'), lab)).fetchone()
                        if not row: return self.send(404, {'error': 'nicht gefunden'})
                        a1_v5pdf.HIST_ANY_LAB = True
                        try: rows = a1_v5pdf.history(c, dict(row), lab, 12)
                        finally: a1_v5pdf.HIST_ANY_LAB = False
                        out = [pack(c, dict(row), lab)] + [pack(c, dict(r), lab) for r in rows]
                        out += archive_rows(row['customer_key'], row['point_label'] or row['sample_label'], {o['probe'] for o in out})
                    finally: c.close()
                if out:
                    cur = out[0]; rest = [o for o in out[1:] if (o.get('datum') or '') <= (cur.get('datum') or '9999')]
                    rest.sort(key=lambda o: o.get('datum') or '', reverse=True); out = [cur] + rest[:20]
                return self.send(200, {'reihen': out})
            if p == '/x/api/prev':
                if scope_owner(me) is not None and not _db_sample_ok(me, g('id'), g('sample'), g('lab') or 'ALS'): return self.send(403, {'error': 'keine Berechtigung'})
                lab = g('lab') or 'ALS'
                sys.path.insert(0, '/opt/a1-extra'); import a1_v5pdf
                c = sqlite3.connect('file:' + APPROVED + '?mode=ro', uri=True); c.row_factory = sqlite3.Row
                try:
                    row = c.execute('select * from pilot_eligible_sample where source_id=? and sample_id=? and laboratory=?', (g('id'), g('sample'), lab)).fetchone()
                    if not row: return self.send(404, {'error': 'nicht gefunden'})
                    h = a1_v5pdf.history(c, dict(row), lab, 1)
                    if not h: return self.send(200, {'prev': None})
                    return self.send(200, {'prev': {'datum': h[0].get('sampled_at') or h[0].get('report_date'), 'probe': h[0].get('external_sample_id'), 'results': a1_v5pdf.results(c, h[0]['sample_id'], h[0]['source_id'])}})
                finally: c.close()
            if p == '/x/api/owners':
                return self.send(200, [{'id': a, 'label': b} for a, b in owner_maps()[3]])
            if p == '/x/api/tracking':
                sc = scope_owner(me)
                if sc is None: return self.send(200, build_tracking(g('owner')))
                t = tracking_scoped(sc); sh = shared_probes(me) - {x['probe'] for x in t['proben']}
                if sh: t['proben'] += [x for x in build_tracking('')['proben'] if x.get('probe') in sh]
                return self.send(200, t)
            if p == '/x/api/forum':
                c = db()
                fs = [dict(r) for r in c.execute('select f.*, (select count(*) from topic t where t.forum_id=f.id) topics from forum f order by f.id')]
                return self.send(200, fs)
            m = re.fullmatch(r'/x/api/forum/(\d+)', p)
            if m:
                c = db(); f = c.execute('select * from forum where id=?', (int(m.group(1)),)).fetchone()
                if not f: return self.send(404, {'error': 'not found'})
                ts = [dict(r) for r in c.execute('select t.*, (select count(*) from post p where p.topic_id=t.id) posts from topic t where forum_id=? order by coalesce(last,created) desc', (f['id'],))]
                return self.send(200, {'forum': dict(f), 'topics': ts})
            m = re.fullmatch(r'/x/api/topic/(\d+)', p)
            if m:
                c = db(); t = c.execute('select * from topic where id=?', (int(m.group(1)),)).fetchone()
                if not t: return self.send(404, {'error': 'not found'})
                ps = [dict(r) for r in c.execute('select * from post where topic_id=? order by id', (t['id'],))]
                return self.send(200, {'topic': dict(t), 'posts': ps})
            if p == '/x/api/handed' and me['role'] == 'a1-admin':
                c = db(); return self.send(200, {r['user']: r['at'] for r in c.execute('select * from handed')})
            return self.send(404, {'error': 'not found'})
        except Exception as e:
            return self.send(500, {'error': type(e).__name__})
    def do_POST(self):
        me = self.ident()
        if not me: return self.send(403, {'error': 'forbidden'})
        if self.headers.get('Origin') not in (None, 'https://' + HOST) or self.headers.get('Sec-Fetch-Site') == 'cross-site':
            return self.send(403, {'error': 'origin'})
        p = urlparse(self.path).path; now = datetime.datetime.now().isoformat(timespec='seconds')
        try:
            b = self.body_json(); c = db()
            if p == '/x/api/manuell':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                art = 'wert' if b.get('art') == 'wert' else 'feld'; feld = str(b.get('feld') or '').strip()[:120]
                if not feld or (art == 'feld' and feld not in MAN_FELDER): return self.send(400, {'error': 'Feld ungültig'})
                probe = str(b.get('probe') or '').strip()[:80]; grund = str(b.get('grund') or '').strip()[:500]
                if not probe or not grund: return self.send(400, {'error': 'Probe und Grund nötig'})
                c.execute('insert into manuell(ts,user,probe,art,feld,wert,einheit,labor,grund) values(?,?,?,?,?,?,?,?,?)', (now, me['user'], probe, art, feld, str(b.get('wert') or '').strip()[:80], str(b.get('einheit') or '').strip()[:40], str(b.get('labor') or '').strip()[:40], grund))
                c.commit(); log_abruf(me, 'Manuelle Erfassung (Entwurf): ' + feld, probe); return self.send(200, {'ok': True})
            if p == '/x/api/manuell/freigabe':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                r = c.execute('select * from manuell where id=?', (int(b.get('id') or 0),)).fetchone()
                if not r or r['status'] != 'entwurf': return self.send(400, {'error': 'nicht offen'})
                if r['user'] == me['user']: return self.send(400, {'error': 'Vier-Augen-Prinzip: Freigabe durch eine zweite Person'})
                c.execute("update manuell set status='freigegeben', freigabe_user=?, freigabe_ts=? where id=?", (me['user'], now, r['id'])); c.commit()
                log_abruf(me, 'Manuelle Erfassung freigegeben: ' + r['feld'], r['probe']); return self.send(200, {'ok': True})
            if p == '/x/api/manuell/verwerfen':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                c.execute("update manuell set status='verworfen', freigabe_user=?, freigabe_ts=? where id=? and status='entwurf'", (me['user'], now, int(b.get('id') or 0))); c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/erreich/regel':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                rg = b.get('regel') or {}; clean = {}
                for d in ('1','2','3','4','5','6','7'):
                    sl = rg.get(d) or []
                    clean[d] = [[str(a)[:5], str(z)[:5]] for a, z in sl[:3] if re.fullmatch(r'\d\d:\d\d', str(a)) and re.fullmatch(r'\d\d:\d\d', str(z))]
                tel = re.sub(r'[^0-9+ /-]', '', str(b.get('telefon') or ''))[:30]
                c.execute('insert into erreich_regel(user,regel,telefon,ts) values(?,?,?,?) on conflict(user) do update set regel=excluded.regel,telefon=excluded.telefon,ts=excluded.ts', (me['user'], json.dumps(clean), tel, now))
                c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/erreich/ausnahme':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                art = str(b.get('art') or '')
                if art not in ('urlaub', 'krank', 'termin', 'aussendienst', 'zusatz', 'abwesend'): return self.send(400, {'error': 'Art'})
                von = str(b.get('von') or '')[:10]; bis = str(b.get('bis') or von)[:10]
                if not re.fullmatch(r'\d{4}-\d\d-\d\d', von) or not re.fullmatch(r'\d{4}-\d\d-\d\d', bis) or bis < von: return self.send(400, {'error': 'Datum'})
                zv = str(b.get('zeit_von') or '')[:5]; zb = str(b.get('zeit_bis') or '')[:5]
                c.execute('insert into erreich_ausn(user,von,bis,art,zeit_von,zeit_bis,notiz,ts) values(?,?,?,?,?,?,?,?)', (me['user'], von, bis, art, zv, zb, str(b.get('notiz') or '')[:200], now))
                c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/erreich/ausnahme/loeschen':
                c.execute('delete from erreich_ausn where id=? and user=?', (int(b.get('id') or 0), me['user'])); c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/ms-login':
                if not (me['role'] == 'a1-admin' and is_fuehrung(me)): return self.send(403, {'error': 'nur Admin'})
                f = STATE / 'ms_login.json'
                try: d = json.loads(f.read_text(encoding='utf-8'))
                except Exception: d = {}
                for k in ('tenant', 'client_id'):
                    if b.get(k): d[k] = re.sub(r'[^A-Za-z0-9.-]', '', str(b[k]))[:64]
                if b.get('secret'): d['secret'] = str(b['secret']).strip()[:256]
                d['ts'] = now; d['von'] = me['user']
                f.write_text(json.dumps(d), encoding='utf-8'); os.chmod(f, 0o600)
                log_abruf(me, 'MS-Login-Daten hinterlegt', ''); return self.send(200, {'ok': True, 'secret_gesetzt': bool(d.get('secret'))})
            if p == '/x/api/archiv/vorschlag':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                st = str(b.get('scope_typ') or ''); sc = str(b.get('scope') or '')[:40]
                if st not in ('kunde', 'kunde_jahr') or not re.fullmatch(r'[0-9A-Za-z|?-]{1,40}', sc): return self.send(400, {'error': 'Umfang ungültig'})
                if not str(b.get('notiz') or '').strip(): return self.send(400, {'error': 'Bitte kurz notieren, was stichprobenhaft geprüft wurde'})
                c.execute('insert into archiv_freigabe(ts,user,scope_typ,scope,notiz) values(?,?,?,?,?)', (now, me['user'], st, sc, str(b.get('notiz'))[:500]))
                c.commit(); log_abruf(me, 'Archiv-Freigabe vorgeschlagen', st + ':' + sc); return self.send(200, {'ok': True})
            if p == '/x/api/archiv/freigabe':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                r = c.execute('select * from archiv_freigabe where id=?', (int(b.get('id') or 0),)).fetchone()
                if not r or r['status'] != 'vorgeschlagen': return self.send(400, {'error': 'nicht offen'})
                if r['user'] == me['user']: return self.send(400, {'error': 'Vier-Augen-Prinzip: Freigabe durch eine zweite Person'})
                c.execute("update archiv_freigabe set status='freigegeben', freigabe_user=?, freigabe_ts=? where id=?", (me['user'], now, r['id'])); c.commit()
                log_abruf(me, 'Archiv freigegeben', r['scope_typ'] + ':' + r['scope']); return self.send(200, {'ok': True})
            if p == '/x/api/archiv/verwerfen':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                c.execute("update archiv_freigabe set status='verworfen', freigabe_user=?, freigabe_ts=? where id=? and status in ('vorgeschlagen','freigegeben')", (me['user'], now, int(b.get('id') or 0))); c.commit()
                return self.send(200, {'ok': True})
            if p == '/x/api/befund':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                st = str(b.get('status') or '')
                if st not in ('bestaetigt', 'nachmessung', 'korrektur', 'kein_befund', 'kommentar'): return self.send(400, {'error': 'Status'})
                probe = str(b.get('probe') or '')[:80]; kom = str(b.get('kommentar') or '')[:1000]
                if st in ('kein_befund', 'nachmessung') and not kom: return self.send(400, {'error': 'Begründung nötig'})
                c.execute('insert into befund(ts,user,probe,status,kommentar) values(?,?,?,?,?)', (now, me['user'], probe, st, kom))
                if st == 'bestaetigt' and b.get('betreuer_user'):
                    c.execute('insert into share(ts,von,an,probe,ref,notiz) values(?,?,?,?,?,?)', (now, me['user'], str(b['betreuer_user'])[:128], probe, json.dumps({'t': 'kw', 'probe': probe, 'kunde': str(b.get('kunde') or '')[:120]}), 'Labor bestätigt kritischen Befund: ' + (kom or 'bitte Kunden kontaktieren')))
                c.commit(); log_abruf(me, 'Befund: ' + st, probe); return self.send(200, {'ok': True})
            if p == '/x/api/anfrage':
                probe = str(b.get('probe') or '')[:80]; typ = str(b.get('typ') or '')[:80]; text = str(b.get('text') or '')[:2000]
                if not probe or not text: return self.send(400, {'error': 'Probe und Text nötig'})
                if not probe_allowed(me, probe): return self.send(403, {'error': 'keine Berechtigung'})
                c.execute('insert into anfrage(ts,user,probe,typ,text) values(?,?,?,?,?)', (now, me['user'], probe, typ, text)); c.commit()
                log_abruf(me, 'Anfrage ans Labor: ' + typ, probe); return self.send(200, {'ok': True})
            if p == '/x/api/anfrage/erledigt':
                if not is_labor(me): return self.send(403, {'error': 'nur Laborteam'})
                c.execute("update anfrage set status='erledigt', erledigt_user=?, erledigt_ts=? where id=?", (me['user'], now, int(b.get('id') or 0))); c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/share':
                an = [str(x)[:128] for x in (b.get('an') or []) if re.fullmatch(r'[A-Za-z0-9._@-]{1,128}', str(x))][:20]
                probe = str(b.get('probe') or '')[:80]; ref = json.dumps(b.get('ref') or {}, ensure_ascii=False)[:600]; notiz = str(b.get('notiz') or '')[:1000]
                if not an or not probe: return self.send(400, {'error': 'Empfänger und Probe nötig'})
                if not probe_allowed(me, probe): return self.send(403, {'error': 'nur eigene Proben können geteilt werden'})
                for a in an: c.execute('insert into share(ts,von,an,probe,ref,notiz) values(?,?,?,?,?,?)', (now, me['user'], a, probe, ref, notiz))
                c.commit(); log_abruf(me, 'Bericht freigegeben an ' + ', '.join(an), probe); return self.send(200, {'ok': True, 'n': len(an)})
            if p == '/x/api/share/gelesen':
                c.execute('update share set gelesen=1 where id=?', (int(b.get('id') or 0),)); c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/prefs':
                allowed = {k: b.get(k) for k in ('email', 'betreff', 'text', 'ereignisse', 'aktiv', 'betreuer_id', 'kanal', 'sortierung', 'theme')}
                c.execute('insert into prefs(user,data,updated) values(?,?,?) on conflict(user) do update set data=excluded.data,updated=excluded.updated', (me['user'], json.dumps(allowed, ensure_ascii=False), now))
                c.commit(); return self.send(200, {'ok': True})
            if p == '/x/api/forum':
                t = str(b.get('title', '')).strip()[:120]
                if not t: return self.send(400, {'error': 'title'})
                c.execute('insert into forum(title,descr,created_by,created) values(?,?,?,?)', (t, str(b.get('descr', ''))[:300], me['user'], now)); c.commit()
                return self.send(200, {'ok': True})
            m = re.fullmatch(r'/x/api/forum/(\d+)/topic', p)
            if m:
                t = str(b.get('title', '')).strip()[:160]; body = str(b.get('body', '')).strip()[:8000]
                if not t or not body: return self.send(400, {'error': 'input'})
                cur = c.execute('insert into topic(forum_id,title,created_by,created,last) values(?,?,?,?,?)', (int(m.group(1)), t, me['user'], now, now))
                c.execute('insert into post(topic_id,body,created_by,created) values(?,?,?,?)', (cur.lastrowid, body, me['user'], now)); c.commit()
                return self.send(200, {'ok': True, 'id': cur.lastrowid})
            m = re.fullmatch(r'/x/api/topic/(\d+)/reply', p)
            if m:
                body = str(b.get('body', '')).strip()[:8000]
                if not body: return self.send(400, {'error': 'input'})
                c.execute('insert into post(topic_id,body,created_by,created) values(?,?,?,?)', (int(m.group(1)), body, me['user'], now))
                c.execute('update topic set last=? where id=?', (now, int(m.group(1)))); c.commit()
                return self.send(200, {'ok': True})
            if p == '/x/api/handed' and me['role'] == 'a1-admin':
                user = str(b.get('user', ''))[:128]
                if b.get('done'): c.execute('insert or replace into handed(user,by,at) values(?,?,?)', (user, me['user'], now))
                else: c.execute('delete from handed where user=?', (user,))
                c.commit(); return self.send(200, {'ok': True})
            return self.send(404, {'error': 'not found'})
        except Exception as e:
            return self.send(400, {'error': type(e).__name__})

class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 256

if __name__ == '__main__':
    try: os.unlink(SOCK)
    except FileNotFoundError: pass
    srv = S(SOCK, H)
    os.chmod(SOCK, 0o660)
    db().close()
    srv.serve_forever()
