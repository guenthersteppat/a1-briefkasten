"""SaM-Auswertung im alten Querformat (v5-Stil): Seite 1 Verlaufstabelle, Seite 2 Spurenelemente + weitere Werte.
Nur freigegebene Werte aus approved.sqlite (read-only). '<' und leere Werte werden nie zu 0."""
from io import BytesIO
from pathlib import Path
import re

CODE = Path('/run/a1-pilot-release/code')
LOGO = Path('/etc/a1-extra/static/logo.png')
GREEN, DARK, INK, MUTED, RULE = '#5B8C2A', '#3F6B1E', '#1E231C', '#5A6157', '#B9C4B0'

# column: (header, unit hint, aliases)
COLS = [
    ('pH', '[-]', ('pH-Wert', 'pH')),
    ('FOS', '', ('FOS (titr.)', 'FOS')),
    ('TAC', '', ('Pufferkapazität', 'TAC')),
    ('FOS/TAC', '[-]', ('FOS (titr.)/TAC', 'FOS/TAC')),
    ('NH4-N', '', ('Ammonium-Stickstoff (NH4-N)', 'NH4-N')),
    ('TS', '', ('Trockenrückstand (105°C)', 'TS', 'Trockensubstanz')),
    ('oTS', '', ('organische Trockensubstanz (550°C)', 'oTS')),
    ('GV', '[% TS]', ('__GV__',)),
    ('ES', '', ('Essigsäure',)),
    ('PS', '', ('Propionsäure',)),
    ('iBS', '', ('iso-Buttersäure',)),
    ('nBS', '', ('n-Buttersäure',)),
    ('iVS', '', ('iso-Valeriansäure',)),
    ('nVS', '', ('Valeriansäure', 'n-Valeriansäure')),
    ('iCS', '', ('iso-Capronsäure',)),
    ('nCS', '', ('Capronsäure', 'n-Capronsäure')),
    ('HAc-Äq', '', ('Essigsäureäquivalent', 'Essigsäure-Äquivalent')),
]
GROUPS = [('Basisbestimmung', 0, 5), ('TS/oTS', 5, 8), ('Säurespektrum', 8, 17)]
SPUREN = [('Cobalt (Co)', 'Co'), ('Kupfer (Cu)', 'Cu'), ('Eisen (Fe)', 'Fe'), ('Mangan (Mn)', 'Mn'), ('Molybdän (Mo)', 'Mo'),
          ('Nickel (Ni)', 'Ni'), ('Selen (Se)', 'Se'), ('Wolfram (W)', 'W'), ('Zink (Zn)', 'Zn'), ('Schwefel (S)', 'S')]


def norm(s):
    return re.sub(r'\s+', '', str(s or '').casefold())


def date_de(v):
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)', str(v or ''))
    return f'{m[3]}.{m[2]}.{m[1]}' if m else ''


def fmt(raw):
    s = str(raw or '').strip()
    if not s:
        return ''
    t = re.fullmatch(r'([<>]?)\s*(-?\d{1,3}(?:\.\d{3})+(?:,\d+)?)', s)
    if t:  # deutsche Tausenderpunkte (z. B. 2.800 mg/l) – nicht als Dezimalzahl lesen
        return s.replace(' ', '')
    m = re.fullmatch(r'([<>]?)\s*(-?\d+(?:[.,]\d+)?)', s)
    if not m:
        return s
    pre, num = m[1], m[2].replace(',', '.')
    try:
        f = float(num)
    except ValueError:
        return s
    dec = len(num.split('.')[1]) if '.' in num else 0
    out = f'{f:,.{dec}f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return pre + out


def _num(t):
    t = str(t or '').strip()
    if re.fullmatch(r'-?\d{1,3}(\.\d{3})+(,\d+)?', t): t = t.replace('.', '')
    try: return float(t.replace(',', '.'))
    except ValueError: return None


def _fmt_num(v):
    d = 3 if v < 1 else 2 if v < 10 else 1 if v < 100 else 0
    return fmt(('%.*f' % (d, v)).replace('.', ','))


def trace_fm_ts(res, lbl, sym):
    """Spurenelement je Frischmasse (FM) und Trockenmasse (TS). Gemeldete Werte unverändert; fehlende Seite aus TS-Gehalt derselben Probe berechnet (mit *). '<' wird nicht umgerechnet."""
    keys = {norm(lbl), norm(sym)}
    fm = ts = None
    for r in res:
        n = norm(r['parameter_raw']); u = str(r.get('unit_raw') or '') + ' ' + str(r.get('basis') or '')
        base = re.sub(r'\(ts\)$', '', n)
        if base not in keys and n not in keys: continue
        is_ts = n.endswith('(ts)') or re.search(r'\bTS\b', u) is not None
        if is_ts and ts is None: ts = r
        elif not is_ts and fm is None: fm = r
    tsr = pick(res, ('Trockenrückstand (105°C)', 'TS', 'Trockensubstanz'))
    tsp = _num(tsr['raw']) if tsr else None
    if tsr and tsp is not None and 'g/kg' in str(tsr.get('unit_raw') or ''): tsp = tsp / 10
    f_s = fmt(fm['raw']) if fm else ''; t_s = fmt(ts['raw']) if ts else ''; calc = False
    if fm and 'mg/l' in str(fm.get('unit_raw') or ''): f_s += ' mg/l'
    if fm and not ts and tsp and _num(fm['raw']) is not None and 'mg/l' not in str(fm.get('unit_raw') or ''):
        t_s = _fmt_num(_num(fm['raw']) / (tsp / 100)) + '*'; calc = True
    if ts and not fm and tsp and _num(ts['raw']) is not None:
        f_s = _fmt_num(_num(ts['raw']) * tsp / 100) + '*'; calc = True
    return f_s, t_s, calc


def results(db, sample_id, source_id):
    return [dict(r) for r in db.execute(
        "SELECT parameter_raw,raw,unit_raw,basis,method FROM result WHERE sample_id=? AND source_document_id=? AND release_status='released'",
        (sample_id, source_id))]


def gv(res):
    def f(r):
        t = str((r or {}).get('raw') or '').strip()
        if not re.fullmatch(r'\d+(,\d+)?', t): return None
        return float(t.replace(',', '.'))
    ots_r = pick(res, ('organische Trockensubstanz (550°C)', 'oTS'))
    if ots_r and 'TS' in str(ots_r.get('unit_raw') or '').replace('Gew', ''): return None  # oTS schon in % TS -> keine Umrechnung
    ts = f(pick(res, ('Trockenrückstand (105°C)', 'TS', 'Trockensubstanz'))); ots = f(ots_r)
    if not ts or ots is None or ots > ts: return None  # nur plausibel, wenn oTS (OS) <= TS
    return {'parameter_raw': 'GV', 'raw': ('%.1f' % (ots / ts * 100)).replace('.', ','), 'unit_raw': '% TS', 'basis': '', 'method': 'berechnet oTS/TS×100'}


def pick(res, aliases):
    if aliases == ('__GV__',):
        return gv(res)
    keys = [norm(a) for a in aliases]
    for k in keys:
        for r in res:
            if norm(r['parameter_raw']) == k:
                return r
    return None


HIST_ANY_LAB = False
# Laborverweis per Nummer wie in den bisherigen SaM-Berichten. Aus, bis Simone die Nummern bestätigt hat.
LAB_NUMBERS = True
LAB_NO = {'A1': 1, 'A1-Analytik': 1, 'Wattrix': 2, 'LUFA Nord-West': 3, 'MT-Energie': 4, 'ALS': 5, 'Wessling': 5,
          'K&W': 6, 'K&W/NESLab': 6, 'LKS': 7, 'T&B': 8, 'AGROLAB': 9, 'Agrolab': 9, 'BO': 10}
LAB_LEGEND = ('1 = A1-Analytik GmbH; 2 = Wattrix Labor GmbH; 3 = LUFA Nord-West; 4 = MT-Energie GmbH; 5 = Wessling/ALS; '
              '6 = K&W Natural Energy Services (NESLab); 7 = LKS; 8 = T&B; 9 = AGROLAB; 10 = Biogasoptimierer GmbH')
def lab_label(x):
    x = str(x or '')
    return str(LAB_NO.get(x, x)) if LAB_NUMBERS else x

def history(db, doc, lab, n=9):
    point = doc.get('sampling_point_id')
    if not point:
        return []
    rows = db.execute("""SELECT source_id,sample_id,external_sample_id,sampled_at,report_date,laboratory FROM pilot_eligible_sample
        WHERE sampling_point_id=? AND (laboratory=? OR ?) AND sample_id<>? AND coalesce(sampled_at,report_date)<=coalesce(?,?)
        ORDER BY coalesce(sampled_at,report_date) DESC LIMIT ?""",
        (point, lab, 1 if HIST_ANY_LAB else 0, doc['sample_id'], doc.get('sampled_at'), doc.get('report_date'), n)).fetchall()
    rows = [dict(r) for r in rows]
    if len(rows) < n and doc.get('customer_key'):
        # Fallback: gleiche Kundennummer + gleiche Probenstelle (normalisierter Name), auch über andere Berichtsnummern
        def nb(x):
            x = re.sub(r'f\d{5}', '', str(x or '').lower()); x = re.sub(r'\(.*?\)', '', x)
            x = x.replace('hauptfermenter', 'hf').replace('nachgärer', 'ng').replace('fermenter', 'f').replace('digestor', 'd')
            x = re.sub(r'^s?\d{5}', '', x); return re.sub(r'[^a-z0-9]', '', x)
        key = nb(doc.get('point_label') or doc.get('sample_label'))
        have = {r['sample_id'] for r in rows} | {doc['sample_id']}
        if key:
            try:
                cand = db.execute("""SELECT source_id,sample_id,external_sample_id,sampled_at,report_date,laboratory,point_label,sample_label FROM pilot_eligible_sample
                    WHERE customer_key=? AND (laboratory=? OR ?) AND coalesce(sampled_at,report_date)<=coalesce(?,?)
                    ORDER BY coalesce(sampled_at,report_date) DESC LIMIT 200""",
                    (doc['customer_key'], lab, 1 if HIST_ANY_LAB else 0, doc.get('sampled_at'), doc.get('report_date'))).fetchall()
            except Exception:
                cand = []
            for r in cand:
                r = dict(r)
                if r['sample_id'] in have or (r.get('external_sample_id') and r.get('external_sample_id') == doc.get('external_sample_id')) or nb(r.get('point_label') or r.get('sample_label')) != key: continue
                rows.append(r); have.add(r['sample_id'])
                if len(rows) >= n: break
        rows.sort(key=lambda r: (r.get('sampled_at') or r.get('report_date') or ''), reverse=True)
    return rows


SUB_RX = re.compile(r'silage|gps|ccm|futter|mais|gras|mist|gülle|guelle|gärrest|gaerrest|feststoff|substrat|getreide|rübe|ruebe|stroh|heu|körner|schrot', re.I)
SUB_GROUPS = [
    ('Nährstoffe (Weender-Analyse)', ('trocken', 'organische tr', 'rohasche', 'asche', 'rohprotein', 'rohfaser', 'rohfett', 'nfe', 'stickstofffreie', 'stärke', 'staerke', 'zucker', 'ndf', 'adf', 'adl', 'elos', 'glühverlust')),
    ('Gärqualität', ('milchsäure', 'essigsäure', 'propionsäure', 'buttersäure', 'valeriansäure', 'capronsäure', 'ethanol', 'propandiol', 'propanol', ' ph ', 'ph-wert', 'ammoniak', 'nh3', 'laktat', 'acetat', 'proteinlösl', 'dlg')),
    ('Energie / Gasertrag', ('energie', 'nel', 'me ', 'gasertrag', 'biogas', 'methan', 'hohenheim', 'gb21', 'kohlenstoff')),
    ('Nährstoffe Düngung (Gärrest/Wirtschaftsdünger)', ('stickstoff', 'ammonium', 'phosphor', 'kalium', 'magnesium', 'calcium', 'schwefel', 'natrium', 'p2o5', 'k2o')),
]
FREMDLABOR = {'ALS': 'ALS Laboratory Group (vorm. Wessling)', 'LKS': 'LKS mbH Lichtenwalde (Futtermittel- und Bodenlabor)', 'K&W': 'K&W Natural Energy Services (NESLab)',
              'K&W/NESLab': 'K&W Natural Energy Services (NESLab)', 'A1': 'A1-Analytik GmbH', 'BO': 'Biogasoptimierer GmbH, Tarp', 'AGROLAB': 'AGROLAB', 'LUFA Nord-West': 'LUFA Nord-West'}


def berichtsart(doc, cur):
    m = str(doc.get('matrix') or doc.get('kind') or '')
    if re.search(r'gärprobe|gaerprobe|fermenter|nachgärer|digestor', m, re.I): return 'gaer'
    if SUB_RX.search(m): return 'sub'
    names = ' '.join(norm(r['parameter_raw']) for r in cur)
    if not re.search(r'fos|pufferkap|tac', names) and re.search(r'rohprotein|rohfaser|milchsäure|stärke', names): return 'sub'
    return 'gaer'


def sub_group(name):
    n = ' ' + str(name).lower() + ' '
    for i, (_, keys) in enumerate(SUB_GROUPS):
        if any(k in n for k in keys): return i
    return len(SUB_GROUPS)


def fremd_text(doc, lab):
    t = 'Analysiert durch Fremdlabor ' + lab_label(lab) + ' = ' + FREMDLABOR.get(lab, lab)
    if doc.get('source_report_no'): t += ' · Prüfbericht ' + str(doc['source_report_no'])
    if doc.get('external_sample_id'): t += ' · Labor-Probennr. ' + str(doc['external_sample_id'])
    return t


def render(db, source_id, sample_id, lab):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib import colors
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    try:
        pdfmetrics.registerFont(TTFont('Carlito', str(CODE / 'Carlito_400Regular.ttf')))
        pdfmetrics.registerFont(TTFont('Carlito-Bold', str(CODE / 'Carlito_700Bold.ttf')))
        F, FB = 'Carlito', 'Carlito-Bold'
    except Exception:
        F, FB = 'Helvetica', 'Helvetica-Bold'
    row = db.execute('SELECT * FROM pilot_eligible_sample WHERE source_id=? AND sample_id=? AND laboratory=?', (source_id, sample_id, lab)).fetchone()
    if not row:
        return None
    doc = dict(row)
    cur = results(db, sample_id, source_id)
    hist = history(db, doc, lab)
    hrows = [(h, results(db, h['sample_id'], h['source_id'])) for h in hist]
    W, H = landscape(A4)
    L, Rr = 34, W - 34
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle('SaM-Power Auswertung ' + str(doc.get('source_report_no') or ''))
    c.setAuthor('SaM-Power GmbH')
    used0 = {norm(a) for _, _, al in COLS for a in al} | {norm(a) for p_ in SPUREN for a in p_} | {norm(a) + '(ts)' for p_ in SPUREN for a in p_}
    has2 = any(pick(cur, p_) for p_ in SPUREN) or any(norm(r['parameter_raw']) not in used0 for r in cur)
    pages = 1 if berichtsart(doc, cur) == 'sub' else 2
    cust = doc.get('label') or doc.get('customer_key') or ''
    probe = doc.get('sample_label') or doc.get('point_label') or doc.get('external_sample_id') or ''

    def col(hex_):
        return colors.HexColor(hex_)

    def header(pno):
        c.setFillColor(col(INK)); c.setFont(FB, 10.5)
        c.drawString(L, H - 40, 'Auswertung:'); c.drawString(L + 90, H - 40, str(doc.get('source_report_no') or ''))
        c.setFont(F, 9.5); c.drawRightString(Rr, H - 40, f'Seite {pno} von {pages}')
        c.setStrokeColor(col(INK)); c.setLineWidth(.8); c.line(L, H - 45, Rr, H - 45)
        c.setFont(FB, 10); c.drawString(L, H - 64, str(cust)[:90])
        try:
            import json as _j
            _a = _j.load(open('/etc/a1-extra/kundenadressen.json', encoding='utf-8')).get(str(doc.get('customer_key') or ''))
        except Exception: _a = None
        if _a:
            c.setFont(F, 8.5)
            if _a.get('strasse'): c.drawString(L, H - 76, _a['strasse'][:45])
            c.drawString(L, H - 87, (' '.join(x for x in (_a.get('plz'), _a.get('ort')) if x) + (', ' + _a['land'] if _a.get('land') else ''))[:45])
        if LOGO.is_file():
            c.drawImage(str(LOGO), Rr - 150, H - 140, width=150, height=75, mask='auto', preserveAspectRatio=True)
        c.setFont(FB, 8.5); c.drawString(Rr - 290, H - 86, 'SaM-Power GmbH')
        c.setFont(F, 8.5)
        for i, t in enumerate(['Schmiedestraße 9', '27419 Lengenbostel', 'Tel.: 04282 63 499-0', 'info@sam-power.de']):
            c.drawString(Rr - 290, H - 98 - i * 11, t)
        c.setFont(FB, 7.5); c.drawRightString(Rr, H - 150, 'Ganzheitliche Biogas-Prozess-Optimierung')
        y = H - 120
        pairs = [('Kundennummer:', doc.get('customer_key')), ('Probenbezeichnung:', probe),
                 ('Prüfgegenstand:', doc.get('matrix') or doc.get('kind') or 'Gärprobe'), ('Probenahmedatum:', date_de(doc.get('sampled_at'))),
                 ('Berichtsdatum:', date_de(doc.get('report_date'))), ('Labor:', lab)]
        for i, (k, v) in enumerate(pairs):
            x = L + (i % 2) * 205; yy = y - (i // 2) * 12
            c.setFont(FB, 8.5); c.drawString(x, yy, k); c.setFont(F, 8.5); c.drawString(x + 92, yy, str(v or '')[:26])
        c.setStrokeColor(col(GREEN)); c.setLineWidth(1.5); c.line(L, H - 160, Rr, H - 160)

    def footer(pno):
        c.setStrokeColor(col(RULE)); c.setLineWidth(.5); c.line(L, 34, Rr, 34)
        c.setFont(F, 7); c.setFillColor(col(MUTED))
        c.drawString(L, 24, f'SaM-Power GmbH · Auswertung · Laborbericht {doc.get("source_report_no") or ""} · ENTWURF – vor Weitergabe prüfen')
        c.drawRightString(Rr, 24, f'Seite {pno} / {pages}')
        c.setFillColor(col(INK))

    if berichtsart(doc, cur) == 'sub':
        return _render_sub(c, buf, doc, cur, hrows, lab, header, footer, F, FB, col, W, H, L, Rr)
    # ---------- Seite 1: Verlaufstabelle ----------
    header(1)
    top = H - 178
    probe_w, date_w, lab_w = 78, 52, 34
    ncol = len(COLS)
    vw = (Rr - L - probe_w - date_w - lab_w) / ncol
    xs = [L, L + probe_w, L + probe_w + date_w] + [L + probe_w + date_w + i * vw for i in range(1, ncol + 1)]
    lab_x = xs[-1]
    # group bar
    c.setFillColor(col(GREEN)); c.rect(L, top - 18, Rr - L, 18, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont(FB, 10)
    c.drawCentredString(L + (probe_w + date_w) / 2, top - 13, 'Probe')
    for name, a, b in GROUPS:
        x0 = xs[2] + a * vw; x1 = xs[2] + b * vw
        c.drawCentredString((x0 + x1) / 2, top - 13, name)
        c.setStrokeColor(colors.white); c.setLineWidth(1); c.line(x0, top - 18, x0, top)
    c.drawCentredString(lab_x + lab_w / 2, top - 13, 'Labor')
    # header rows
    units = {}
    for i, (hd, uh, al) in enumerate(COLS):
        r = pick(cur, al)
        units[i] = uh or ('[' + (r['unit_raw'] or '') + ']' if r and r.get('unit_raw') else '[*]')
    c.setFillColor(col(INK))
    y = top - 30
    c.setFont(FB, 7.6); c.drawCentredString(L + probe_w / 2, y, 'Proben-Nr.'); c.drawCentredString(xs[1] + date_w / 2, y, 'Datum')
    c.setFont(F, 6.3); c.drawCentredString(xs[1] + date_w / 2, y - 9, 'Probenahme')
    for i, (hd, uh, al) in enumerate(COLS):
        cx = xs[2] + i * vw + vw / 2
        c.setFont(FB, 7.6); c.drawCentredString(cx, y, hd)
        c.setFont(F, 6.3); c.drawCentredString(cx, y - 9, units[i][:9])
    c.setFont(FB, 7.6); c.drawCentredString(lab_x + lab_w / 2, y, 'Labor')
    y -= 14
    c.setStrokeColor(col(INK)); c.setLineWidth(.8); c.line(L, y, Rr, y)
    rows = [(doc, cur, True)] + [(h, r, False) for h, r in hrows]
    rh = 15
    for k in range(max(10, len(rows))):
        yy = y - (k + 1) * rh
        c.setStrokeColor(col(RULE)); c.setLineWidth(.4); c.line(L, yy, Rr, yy)
        if k >= len(rows):
            continue
        d, res, isnow = rows[k]
        if isnow:
            c.setFillColor(col('#EEF4E6')); c.rect(L, yy, Rr - L, rh, stroke=0, fill=1); c.setFillColor(col(INK))
        c.setFont(FB if isnow else F, 7.8)
        c.drawCentredString(L + probe_w / 2, yy + 4.5, str(d.get('external_sample_id') or '')[:16])
        c.drawCentredString(xs[1] + date_w / 2, yy + 4.5, date_de(d.get('sampled_at') or d.get('report_date')))
        for i, (hd, uh, al) in enumerate(COLS):
            r = pick(res, al)
            if r:
                c.drawCentredString(xs[2] + i * vw + vw / 2, yy + 4.5, fmt(r['raw'])[:9])
        c.drawCentredString(lab_x + lab_w / 2, yy + 4.5, lab_label(d.get('laboratory') or lab))
    # vertical lines
    bottom = y - max(10, len(rows)) * rh
    c.setStrokeColor(col(RULE)); c.setLineWidth(.4)
    for x in xs + [Rr]:
        c.line(x, top - 18 if x in (L, Rr) else y + 26, x, bottom)
    for name, a, b in GROUPS:
        c.setStrokeColor(col(INK)); c.setLineWidth(.6); c.line(xs[2] + a * vw, top - 18, xs[2] + a * vw, bottom)
    c.line(lab_x, top - 18, lab_x, bottom); c.rect(L, bottom, Rr - L, top - bottom, stroke=1, fill=0)
    yy = bottom - 14
    c.setFont(FB, 8); c.drawString(L, yy, f'{len(rows) - 1} frühere Probe(n) derselben Probenahmestelle. * Originaleinheiten je Labor.')
    yy -= 18; c.setFont(FB, 7.8); c.drawString(L, yy, 'Legende')
    c.setFont(F, 7.2)
    leg = ('pH = pH-Wert; FOS = flüchtige organische Säuren; TAC = Pufferkapazität; NH4-N = Ammoniumstickstoff; TS = Trockensubstanz; '
           'oTS = organische Trockensubstanz; GV = Glühverlust (berechnet: oTS / TS × 100); ES = Essigsäure; PS = Propionsäure; iBS/nBS = iso-/n-Buttersäure; iVS/nVS = iso-/n-Valeriansäure; '
           'iCS/nCS = iso-/n-Capronsäure; HAc-Äq = Essigsäureäquivalent. Leere Felder = keine Werte vorhanden. "<" = unter Bestimmungsgrenze.')
    from reportlab.lib.utils import simpleSplit
    for t in simpleSplit(leg, F, 7.2, Rr - L):
        yy -= 10; c.drawString(L, yy, t)
    if LAB_NUMBERS:
        yy -= 12; c.setFont(FB, 7.8); c.drawString(L, yy, 'Labor'); c.setFont(F, 7.2)
        for t in simpleSplit(LAB_LEGEND, F, 7.2, Rr - L):
            yy -= 10; c.drawString(L, yy, t)
    meth = sorted({(r['method'] or '') for r in cur if r.get('method')})
    if meth:
        yy -= 14; c.setFont(FB, 7.8); c.drawString(L, yy, 'Verwendete Methoden (laut Quelle)'); c.setFont(F, 7.2)
        for t in simpleSplit('; '.join(meth), F, 7.2, Rr - L)[:3]:
            yy -= 10; c.drawString(L, yy, t)
    yy -= 14; c.setFont(F, 7.2); c.setFillColor(col(MUTED)); c.drawString(L, max(yy, 42), fremd_text(doc, lab)[:190]); c.setFillColor(col(INK))
    footer(1); c.showPage()

    # ---------- Seite 2: Verlauf (Diagramm) | Spurenelemente | weitere Werte ----------
    header(2)
    from reportlab.lib.utils import simpleSplit
    top = H - 178
    # --- Diagramm links ---
    gx, gw = L, 360
    c.setFillColor(col(INK)); c.setFont(FB, 9); c.drawString(gx, top - 4, 'Verlauf an dieser Probenahmestelle (Labor je Probe siehe Seite 1)')
    c.setFont(F, 7.5); c.setFillColor(col(MUTED)); c.drawString(gx, top - 15, 'FOS, TAC [Originaleinheit]  |  pH [-], FOS/TAC [-]')
    series_rows = list(reversed(rows))  # alt -> neu
    def num(r):
        if not r: return None
        s = str(r['raw'] or '').strip().replace('.', '').replace(',', '.') if re.fullmatch(r'-?\d{1,3}(\.\d{3})+(,\d+)?', str(r['raw'] or '').strip()) else str(r['raw'] or '').strip().replace(',', '.')
        try: return float(s)
        except ValueError: return None  # '<' und leere Werte werden nicht gezeichnet
    ser = {k: [num(pick(res, al)) for d, res, _ in series_rows] for k, al in
           [('FOS', COLS[1][2]), ('TAC', COLS[2][2]), ('pH', COLS[0][2]), ('FOS/TAC', COLS[3][2])]}
    dates = [(lambda t: t[:6] + t[8:])(date_de(d.get('sampled_at') or d.get('report_date'))) for d, _, _ in series_rows]
    px0, py0, pw, ph = gx + 38, top - 250, gw - 76, 215
    has_chart = sum(1 for k in ser for v in ser[k] if v is not None) > 0
    if not has_chart:
        c.setFillColor(col(MUTED)); c.setFont(F, 8.5)
        c.drawString(gx, top - 40, 'Dieser Laborbericht enthält kein FOS, TAC oder pH.')
        c.drawString(gx, top - 52, 'Die Werte stehen auf Seite 1, ein Verlaufsdiagramm entfällt.')
    if has_chart:
        c.setStrokeColor(col(RULE)); c.setLineWidth(.4)
        left_vals = [v for k in ('FOS', 'TAC') for v in ser[k] if v is not None]
        right_vals = [v for k in ('pH', 'FOS/TAC') for v in ser[k] if v is not None]
        lmax = (max(left_vals) * 1.15) if left_vals else 1
        rmax = max(9.0, max(right_vals) * 1.1) if right_vals else 9.0
        for i in range(5):
            yy = py0 + ph * i / 4
            c.line(px0, yy, px0 + pw, yy)
            c.setFont(F, 6.8); c.setFillColor(col(MUTED))
            c.drawRightString(px0 - 4, yy - 2, fmt(str(round(lmax * i / 4))))
            c.drawString(px0 + pw + 4, yy - 2, fmt(str(round(rmax * i / 4, 1))))
        n = len(series_rows)
        xs_ = [px0 + (pw * (j / (n - 1)) if n > 1 else pw / 2) for j in range(n)]
        for j, d in enumerate(dates):
            if n <= 6 or j % max(1, n // 6) == 0 or j == n - 1:
                c.drawCentredString(xs_[j], py0 - 11, d)
        palette = {'FOS': '#2E86C1', 'TAC': '#F0932B', 'pH': '#D62728', 'FOS/TAC': '#2CA02C'}
        for k, vals in ser.items():
            mx = lmax if k in ('FOS', 'TAC') else rmax
            c.setStrokeColor(col(palette[k])); c.setFillColor(col(palette[k])); c.setLineWidth(1.4)
            pts = [(xs_[j], py0 + ph * v / mx) for j, v in enumerate(vals) if v is not None]
            for a, b in zip(pts, pts[1:]): c.line(a[0], a[1], b[0], b[1])
            for x_, y_ in pts: c.circle(x_, y_, 2.2, stroke=0, fill=1)
        ly = py0 - 28; lx = px0
        for k, colr in palette.items():
            c.setStrokeColor(col(colr)); c.setLineWidth(2); c.line(lx, ly + 3, lx + 16, ly + 3)
            c.setFillColor(col(INK)); c.setFont(F, 7.5); c.drawString(lx + 20, ly, k); lx += 70
        c.setFillColor(col(MUTED)); c.setFont(F, 7)
        c.drawString(gx, ly - 14, 'Werte "<" (unter Bestimmungsgrenze) und leere Felder werden nicht gezeichnet.')
    # --- Spurenelemente rechts oben ---
    x0 = L + gw + 24; w = Rr - x0
    c.setFillColor(col(GREEN)); c.rect(x0, top - 18, w, 18, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont(FB, 10); c.drawCentredString(x0 + w / 2, top - 13, 'Ergebnisse der Spurenelement-Analyse')
    trace_hist = [(h, r) for h, r in hrows if any(pick(r, p_) for p_ in SPUREN)][:2]
    cw = [96, 52, 52] + ([(w - 200) / len(trace_hist)] * len(trace_hist) if trace_hist else []) 
    if not trace_hist: cw[1] = cw[2] = (w - 96) / 2
    cx = [x0]
    for v in cw: cx.append(cx[-1] + v)
    y = top - 30; c.setFillColor(col(INK)); c.setFont(FB, 7.6)
    c.drawString(cx[0] + 4, y, 'Parameter')
    c.drawCentredString(cx[1] + cw[1] / 2, y, 'Frischmasse'); c.drawCentredString(cx[2] + cw[2] / 2, y, 'Trockenmasse')
    for j, (d, r) in enumerate(trace_hist):
        c.drawCentredString(cx[3 + j] + cw[3 + j] / 2, y, date_de(d.get('sampled_at') or d.get('report_date')))
    c.setFont(F, 6.3)
    c.drawCentredString(cx[1] + cw[1] / 2, y - 8, '[mg/kg FM]'); c.drawCentredString(cx[2] + cw[2] / 2, y - 8, '[mg/kg TS]')
    for j in range(len(trace_hist)): c.drawCentredString(cx[3 + j] + cw[3 + j] / 2, y - 8, '[FM, frühere]')
    y -= 13; c.setStrokeColor(col(INK)); c.setLineWidth(.6); c.line(x0, y, x0 + w, y)
    c.setFont(F, 7.6); calc = False
    if not any(pick(cur, p_) for p_ in SPUREN):
        y -= 13; c.setFillColor(col(MUTED)); c.drawString(x0 + 4, y + 3.5, 'Für diese Probe wurden keine Spurenelemente beauftragt.'); c.setFillColor(col(INK))
    else:
        for lbl, sym in SPUREN:
            y -= 12
            fm, ts, cf = trace_fm_ts(cur, lbl, sym); calc = calc or cf
            c.drawString(cx[0] + 4, y + 3.5, lbl)
            c.drawCentredString(cx[1] + cw[1] / 2, y + 3.5, fm); c.drawCentredString(cx[2] + cw[2] / 2, y + 3.5, ts)
            for j, (d, r) in enumerate(trace_hist):
                f2, _t2, _c2 = trace_fm_ts(r, lbl, sym)
                c.drawCentredString(cx[3 + j] + cw[3 + j] / 2, y + 3.5, f2)
            c.setStrokeColor(col(RULE)); c.setLineWidth(.4); c.line(x0, y, x0 + w, y)
        if calc:
            y -= 10; c.setFont(F, 6.5); c.setFillColor(col(MUTED))
            c.drawString(x0 + 4, y + 2, '* berechnet aus dem Trockensubstanzgehalt (TS) derselben Probe, gleiches Labor. Übrige Werte wie vom Labor gemeldet.')
            c.setFillColor(col(INK)); c.setFont(F, 7.6)
    c.setStrokeColor(col(INK)); c.setLineWidth(.6); c.rect(x0, y, w, top - y, stroke=1, fill=0)
    # --- weitere Messwerte rechts unten ---
    rest = [r for r in cur if norm(r['parameter_raw']) not in used0]
    top2 = y - 16
    c.setFillColor(col(GREEN)); c.rect(x0, top2 - 18, w, 18, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont(FB, 10); c.drawCentredString(x0 + w / 2, top2 - 13, 'Weitere Messwerte der aktuellen Probe')
    y = top2 - 30; c.setFillColor(col(INK)); c.setFont(FB, 7.6)
    c.drawString(x0 + 4, y, 'Parameter'); c.drawRightString(x0 + 175, y, 'Wert'); c.drawString(x0 + 182, y, 'Einheit'); c.drawString(x0 + 225, y, 'Methode')
    y -= 5; c.line(x0, y, x0 + w, y); c.setFont(F, 7.4)
    if not rest:
        y -= 12; c.setFillColor(col(MUTED)); c.drawString(x0 + 4, y + 3.5, 'Keine weiteren Messwerte.'); c.setFillColor(col(INK))
    for r in rest[:max(0, int((y - 60) // 12))]:
        y -= 12
        c.drawString(x0 + 4, y + 3.5, str(r['parameter_raw'])[:32]); c.drawRightString(x0 + 175, y + 3.5, fmt(r['raw']))
        c.drawString(x0 + 182, y + 3.5, str(r['unit_raw'] or '')[:9]); c.drawString(x0 + 225, y + 3.5, str(r['method'] or '')[:22])
        c.setStrokeColor(col(RULE)); c.line(x0, y, x0 + w, y)
    footer(2); c.showPage(); c.save()
    return buf.getvalue()


def _render_sub(c, buf, doc, cur, hrows, lab, header, footer, F, FB, col, W, H, L, Rr):
    """Substrat-/Silage-/Gärrest-Layout: Werte gruppiert wie im Futterattest, keine Fermenter-Ampel."""
    from reportlab.lib import colors
    from reportlab.lib.utils import simpleSplit
    header(1)
    prev = [(h, r) for h, r in hrows if r][:3]
    top = H - 178
    c.setFillColor(col(INK)); c.setFont(FB, 11)
    c.drawString(L, top - 4, 'Analytischer Befund – ' + str(doc.get('matrix') or 'Substrat'))
    c.setFont(F, 7.6); c.setFillColor(col(MUTED))
    c.drawString(L, top - 15, 'Werte wie vom Labor geliefert (Einheit/Bezug laut Labor, nicht umgerechnet). Keine Fermenter-Ampel – Substrat-/Futtermittelprobe.')
    c.setFillColor(col(INK))
    def base(n): return re.sub(r'\s*\(TS\)\s*$', '', str(n)).strip()
    ts_of = {base(r['parameter_raw']): r for r in cur if re.search(r'\(TS\)\s*$', str(r['parameter_raw']))}
    main = [r for r in cur if not re.search(r'\(TS\)\s*$', str(r['parameter_raw']))]
    main += [r for b, r in ts_of.items() if not any(base(m_['parameter_raw']) == b for m_ in main)]
    hasts = bool(ts_of)
    cw = [200, 62, 62] + ([62] if hasts else []) + [62] * len(prev)
    xs = [L]
    for w_ in cw: xs.append(xs[-1] + w_)
    xr = min(Rr, xs[-1] + 120)
    y = top - 32
    c.setFillColor(col(GREEN)); c.rect(L, y - 4, xr - L, 16, stroke=0, fill=1); c.setFillColor(colors.white); c.setFont(FB, 8.2)
    c.drawString(L + 4, y + 1, 'Parameter'); c.drawCentredString(xs[1] + 31, y + 1, 'Einheit')
    c.drawCentredString(xs[2] + 31, y + 1, 'aktuell'); k0 = 3
    if hasts: c.drawCentredString(xs[3] + 31, y + 1, 'aktuell (TS)'); k0 = 4
    for j, (h, _) in enumerate(prev):
        c.drawCentredString(xs[k0 + j] + 31, y + 1, date_de(h.get('sampled_at') or h.get('report_date')))
    c.drawString(xs[k0 + len(prev)] + 6, y + 1, 'Bezug / Methode')
    c.setFillColor(col(INK))
    rows = sorted(main, key=lambda r: sub_group(r['parameter_raw']))
    names = [n for n, _ in SUB_GROUPS] + ['Weitere Werte']
    y -= 6; g_last = None; rh = 11
    for r in rows:
        if y < 78: break
        g = sub_group(r['parameter_raw'])
        if g != g_last:
            y -= 13; c.setFillColor(col('#EEF4E6')); c.rect(L, y - 3, xr - L, 12.5, stroke=0, fill=1)
            c.setFillColor(col(DARK)); c.setFont(FB, 8.2); c.drawString(L + 4, y + 0.5, names[g]); c.setFillColor(col(INK)); g_last = g
        y -= rh
        isTS = re.search(r'\(TS\)\s*$', str(r['parameter_raw'])) and base(r['parameter_raw']) not in [base(m_['parameter_raw']) for m_ in main if m_ is not r]
        c.setFont(F, 7.8); c.drawString(L + 4, y, base(r['parameter_raw'])[:44])
        u = str(r.get('unit_raw') or ''); tsr = ts_of.get(base(r['parameter_raw'])) if not isTS else r
        c.drawCentredString(xs[1] + 31, y, re.sub(r'\s*(OS|TS)$', '', u)[:12] if hasts else u[:12])
        c.setFont(FB, 7.8)
        if not isTS: c.drawCentredString(xs[2] + 31, y, fmt(r['raw'])[:11])
        if hasts and tsr: c.drawCentredString(xs[3] + 31, y, fmt(tsr['raw'])[:11])
        c.setFont(F, 7.8)
        for j, (h, hr) in enumerate(prev):
            v = pick(hr, (r['parameter_raw'],))
            if v: c.drawCentredString(xs[k0 + j] + 31, y, fmt(v['raw'])[:11])
        c.setFillColor(col(MUTED)); c.drawString(xs[k0 + len(prev)] + 6, y, ' '.join(x for x in (str(r.get('basis') or ''), str(r.get('method') or '')) if x and x not in ('OS', lab))[:26]); c.setFillColor(col(INK))
        c.setStrokeColor(col(RULE)); c.setLineWidth(.3); c.line(L, y - 3, xr, y - 3)
    if not rows:
        y -= 14; c.setFont(F, 8); c.setFillColor(col(MUTED)); c.drawString(L + 4, y, 'Noch keine freigegebenen Werte.'); c.setFillColor(col(INK))
    y -= 16; c.setFont(F, 7.2); c.setFillColor(col(MUTED))
    for t in simpleSplit(fremd_text(doc, lab) + '. "<" = unter Bestimmungsgrenze, leere Felder = nicht untersucht. „aktuell“ = pro kg Originalsubstanz (OS), „aktuell (TS)“ = pro kg Trockensubstanz. Frühere Proben derselben Lagerstelle rechts daneben.', F, 7.2, Rr - L):
        if y < 44: break
        c.drawString(L, y, t); y -= 9.5
    c.setFillColor(col(INK))
    footer(1); c.showPage(); c.save()
    return buf.getvalue()
