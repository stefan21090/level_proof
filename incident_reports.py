"""Level Proof demo-only incident reporting. No outbound integrations."""
from contextlib import contextmanager
import calendar
import json
import math
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from io import BytesIO
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
NOTICE = 'SIMULATED SUBMISSION — NO REAL AUTHORITY HAS BEEN CONTACTED'
ASSESSMENTS = ('Not currently assessed as reportable', 'Requires further assessment', 'Potentially reportable under NIS2')
STAGES = ('Early Warning', 'Incident Notification', 'Intermediate Report', 'Progress Report', 'Final Report')

def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def timestamp(v):
    if not isinstance(v, str): raise ValueError('Timestamp must be ISO 8601 with timezone')
    dt = datetime.fromisoformat(v.replace('Z', '+00:00'))
    if dt.tzinfo is None: raise ValueError('Timestamp requires timezone')
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds')

def month_later(v):
    dt = datetime.fromisoformat(v)
    y, m = dt.year + (dt.month == 12), dt.month % 12 + 1
    return dt.replace(year=y, month=m, day=min(dt.day, calendar.monthrange(y,m)[1])).isoformat(timespec='seconds')

def text(v, default='Unknown', limit=1000):
    if v is None or v == '': return default
    if not isinstance(v, str) or len(v)>limit: raise ValueError('Invalid text field')
    return v.strip() or default

def number(v):
    if v is None: return None
    if type(v) not in (float,int) or not math.isfinite(v) or abs(v)>1e9: raise ValueError('Invalid measurement')
    return float(v)

def normalize(event):
    if not isinstance(event,dict): raise ValueError('Event must be an object')
    event_id = text(event.get('event_id'), '', 160)
    if not event_id: raise ValueError('event_id is required and must be stable')
    level = text(event.get('level'), '', 20).upper()
    if level not in ('DEBUG','INFO','WARNING','ERROR','CRITICAL'): raise ValueError('Invalid event level')
    if level not in ('ERROR','CRITICAL'): return None
    detected = timestamp(event['detected_at']) if event.get('detected_at') else now()
    occurred = timestamp(event['occurred_at']) if event.get('occurred_at') else None
    if occurred and occurred>detected: raise ValueError('Occurrence cannot be after detection')
    country = text(event.get('country'), '', 2).upper()
    if country and (len(country)!=2 or not country.isascii() or not country.isalpha()): raise ValueError('Use a two-letter country code')
    raw = event.get('measurements', [])
    if not isinstance(raw,list) or len(raw)>500: raise ValueError('measurements must be an array of at most 500 points')
    points=[]
    for p in raw:
        if not isinstance(p,dict): raise ValueError('Invalid measurement point')
        points.append({'time':timestamp(p.get('time')), 'sensor':number(p.get('sensor')), 'reference':number(p.get('reference'))})
    points.sort(key=lambda p:p['time'])
    if len({p['time'] for p in points}) != len(points): raise ValueError('Duplicate measurement timestamps')
    # True only when upstream confirms aligned time, unit and vertical reference.
    comparable = event.get('measurements_comparable') is True
    unit = text(event.get('unit'), 'Unknown', 30)
    source = text(event.get('reference_source'))
    datum = text(event.get('vertical_reference'))
    comparable = comparable and unit!='Unknown' and source!='Unknown' and datum!='Unknown'
    paired=[p for p in points if comparable and p['sensor'] is not None and p['reference'] is not None]
    deviations=[abs(p['sensor']-p['reference']) for p in paired]
    peak=max(deviations) if deviations else None
    return {'event_id':event_id, 'level':level, 'detected_at':detected, 'occurred_at':occurred,
            'country':country, 'category':text(event.get('category'),'Unknown Anomaly'),
            'message':text(event.get('message'),'Error logged; details not supplied.'),
            'infrastructure':text(event.get('infrastructure')), 'infrastructure_type':text(event.get('infrastructure_type')),
            'location':text(event.get('location')), 'sensor_id':text(event.get('sensor_id')),
            'organisation':text(event.get('organisation')), 'contact':text(event.get('contact')),
            'unit':unit, 'reference_source':source, 'vertical_reference':datum,
            'sensor_source':text(event.get('sensor_source')), 'measurements':points,
            'measurements_comparable':comparable, 'peak_deviation':peak,
            'uncertainty':text(event.get('uncertainty')), 'confirmed_impact':text(event.get('confirmed_impact')),
            'potential_impact':text(event.get('potential_impact')), 'suspected_cause':text(event.get('suspected_cause')),
            'cyber_relevance':event.get('cyber_relevance') is True,
            'significant_impact':event.get('significant_impact') is True,
            'cross_border_impact':text(event.get('cross_border_impact')),
            'indicators_of_compromise':text(event.get('indicators_of_compromise')),
            'synthetic':event.get('synthetic') is True}

class IncidentStore:
    def __init__(self, db=ROOT/'incidents.sqlite3', config=None):
        self.db=str(db)
        self.config=config if config is not None else json.loads((ROOT/'config.json').read_text(encoding='utf-8'))
        with self.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS versions (id TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(id,version))')
    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.db, timeout=15)
        try:
            with c: yield c
        finally: c.close()
    def _save(self,c,r,new=False):
        body=json.dumps(r,ensure_ascii=False,allow_nan=False)
        if new: c.execute('INSERT INTO reports VALUES (?,?,?)',(r['incident_id'],r['event']['event_id'],body))
        else: c.execute('UPDATE reports SET body=? WHERE id=?',(body,r['incident_id']))
        c.execute('INSERT INTO versions VALUES (?,?,?)',(r['incident_id'],r['version'],body))
    def get(self,rid):
        with self.connect() as c:
            row=c.execute('SELECT body FROM reports WHERE id=?',(rid,)).fetchone()
        return json.loads(row[0]) if row else None
    def list(self):
        with self.connect() as c: rows=c.execute('SELECT body FROM reports ORDER BY rowid DESC').fetchall()
        return [json.loads(x[0]) for x in rows]
    def versions(self,rid):
        with self.connect() as c: rows=c.execute('SELECT body FROM versions WHERE id=? ORDER BY version',(rid,)).fetchall()
        return [json.loads(x[0]) for x in rows]
    def _submit(self,r,stage):
        if r['nis2_assessment']!=ASSESSMENTS[2]: raise ValueError('Incident is not assessed as potentially reportable')
        if not r['authority']: raise ValueError('Country configuration required')
        if any(x['stage']==stage and x['status']=='SIMULATED_SENT' for x in r['submissions']): return
        if stage!='Early Warning' and not any(x['stage']=='Early Warning' and x['status']=='SIMULATED_SENT' for x in r['submissions']): raise ValueError('Early warning required first in this demo')
        if stage in ('Intermediate Report','Progress Report','Final Report') and not any(x['stage']=='Incident Notification' and x['status']=='SIMULATED_SENT' for x in r['submissions']): raise ValueError('Incident notification required first')
        failed=self.config.get('simulate_failure') is True
        receipt={'stage':stage,'timestamp':now(),'status':'SIMULATED_FAILED' if failed else 'SIMULATED_SENT', 'receipt_id':None if failed else 'DEMO-'+uuid.uuid4().hex[:16].upper(),'destination':r['authority']['authority'],'notice':NOTICE}
        r['submissions'].append(receipt)
        r['submission_status']=receipt['status']
        if not failed and stage=='Incident Notification': r['deadlines']['final_report_demo']=month_later(receipt['timestamp'])
        r['timeline'].append({'time':receipt['timestamp'],'description':stage+': '+receipt['status']})
    def record_event(self,event):
        e=normalize(event)
        if e is None: return None
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            previous=c.execute('SELECT body FROM reports WHERE event_id=?',(e['event_id'],)).fetchone()
            if previous: return json.loads(previous[0])
            severity='CRITICAL' if e['level']=='CRITICAL' else 'LOW'
            thresholds=self.config['severity_demo_thresholds_m']
            if severity!='CRITICAL' and e['unit']=='m' and e['peak_deviation'] is not None:
                for label in ('critical','high','medium'):
                    if e['peak_deviation']>=thresholds[label]: severity=label.upper(); break
            if e['significant_impact'] and severity in ('LOW','MEDIUM'): severity='HIGH'
            assessment=ASSESSMENTS[2] if e['cyber_relevance'] and e['significant_impact'] else ASSESSMENTS[1] if e['cyber_relevance'] or e['significant_impact'] or severity in ('HIGH','CRITICAL') else ASSESSMENTS[0]
            rationale='Upstream flags indicate both potential cybersecurity relevance and significant impact; human verification required.' if assessment==ASSESSMENTS[2] else 'Preliminary demo rule only; operational severity does not establish a NIS2 obligation.'
            created=now()
            # No invented awareness timestamp: caller supplies explicit awareness if known.
            aware=timestamp(event['awareness_at']) if event.get('awareness_at') else None
            if aware and aware>created: raise ValueError('Awareness cannot be in the future')
            deadlines={'early_warning':None,'incident_notification':None,'final_report_demo':None}
            if aware and assessment==ASSESSMENTS[2]:
                t=datetime.fromisoformat(aware)
                deadlines.update(early_warning=(t+timedelta(hours=24)).isoformat(),incident_notification=(t+timedelta(hours=72)).isoformat())
            r={'schema_version':'1.0','incident_id':'LP-'+uuid.uuid4().hex[:12].upper(),'version':1,'created_at':created,'updated_at':created,
               'event':e,'severity':severity,'incident_status':'OPEN','report_status':'GENERATED','nis2_assessment':assessment,'assessment_rationale':rationale,
               'authority':self.config['authorities'].get(e['country']), 'awareness_at':aware,'deadlines':deadlines,
               'submission_status':'NOT_REQUIRED' if assessment==ASSESSMENTS[0] else 'ASSESSMENT_PENDING' if assessment==ASSESSMENTS[1] else 'CONFIGURATION_REQUIRED',
               'submissions':[],'timeline':[{'time':e['detected_at'],'description':'Source event detected'},{'time':created,'description':'Internal incident report generated'}],
               'recommended_actions':['Preserve relevant logs and measurement provenance.','Ask qualified personnel to verify sensor and reference data independently.','Assess service impact and cybersecurity relevance with the responsible organisation.'],
               'notice':NOTICE,'demo_only':True}
            if assessment==ASSESSMENTS[2] and r['authority']: self._submit(r,'Early Warning')
            self._save(c,r,True)
            return r
    def update(self,rid,action,value):
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT body FROM reports WHERE id=?',(rid,)).fetchone()
            if not row: raise KeyError(rid)
            r=json.loads(row[0]); before=json.dumps(r,sort_keys=True)
            if action=='status':
                if value not in ('OPEN','INVESTIGATING','RESOLVED'): raise ValueError('Invalid status')
                if value!=r['incident_status']:
                    r['incident_status']=value; r['timeline'].append({'time':now(),'description':'Incident status: '+value})
            elif action=='simulate':
                if value not in STAGES: raise ValueError('Invalid stage')
                if value=='Final Report' and r['incident_status']!='RESOLVED': raise ValueError('Resolve incident first or use Progress Report')
                self._submit(r,value)
            else: raise ValueError('Unknown action')
            if json.dumps(r,sort_keys=True)==before: return r
            r['version']+=1; r['updated_at']=now(); self._save(c,r)
            return r

def demo_event():
    t=datetime.now(timezone.utc).replace(microsecond=0)
    return {'event_id':'DEMO-'+uuid.uuid4().hex,'level':'ERROR','category':'Satellite-Sensor Discrepancy','message':'Synthetic sensor series diverges from the independent reference.', 'detected_at':t.isoformat(),'occurred_at':(t-timedelta(minutes=10)).isoformat(),'awareness_at':t.isoformat(),'country':'IT','infrastructure':'Synthetic water monitoring station','infrastructure_type':'Water level station','location':'Demo location, Italy','sensor_id':'DEMO-SENSOR','organisation':'Level Proof demonstration','unit':'m','sensor_source':'Synthetic sensor data','reference_source':'Synthetic GNSS-IR reference','vertical_reference':'Shared synthetic datum','measurements_comparable':True,'synthetic':True,'cyber_relevance':True,'significant_impact':True,'confirmed_impact':'No real impact; synthetic scenario.','potential_impact':'Illustrative loss of measurement integrity and reliability.','suspected_cause':'Not established; discrepancy alone is not evidence of attack.','measurements':[{'time':(t-timedelta(minutes=(5-i)*5)).isoformat(),'sensor':s,'reference':g} for i,(s,g) in enumerate(zip([.82,.84,.84,.84,.84,.84],[.81,.86,.94,1.16,1.43,1.68]))]}

def make_pdf(r):
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_LEFT
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
    from reportlab.graphics.shapes import Drawing, Line, String, PolyLine, Circle
    from reportlab.lib.pagesizes import A4
    buf=BytesIO(); doc=SimpleDocTemplate(buf,pagesize=A4,rightMargin=42,leftMargin=42,topMargin=50,bottomMargin=45)
    styles=getSampleStyleSheet(); styles.add(ParagraphStyle(name='LPBody',fontName='Helvetica',fontSize=9,leading=13,spaceAfter=5,textColor=colors.HexColor('#263b50'),splitLongWords=True)); styles.add(ParagraphStyle(name='LPSection',fontName='Helvetica-Bold',fontSize=12,leading=16,spaceBefore=12,spaceAfter=6,textColor=colors.HexColor('#126779')))
    story=[]; e=r['event']
    def p(s,style='LPBody'): return Paragraph(escape(str(s if s is not None else 'Not available')),styles[style])
    def section(title, fields):
        story.append(p(title,'LPSection'))
        for k,v in fields: story.append(Paragraph('<b>'+escape(k)+':</b> '+escape(str(v if v is not None else 'Not available')),styles['LPBody']))
    story.extend([p('LEVEL PROOF | Incident report','Title'),p('DEMONSTRATION REPORT — NOT AN OFFICIAL NIS2 NOTIFICATION'),p(r['incident_id']+' | '+r['severity']+' | Version '+str(r['version']))])
    section('01 / Incident identification',[('Category',e['category']),('Event',e['message']),('Source event ID',e['event_id']),('Synthetic data',e['synthetic']),('Detected (UTC)',e['detected_at']),('Occurred (UTC)',e['occurred_at']),('Created',r['created_at']),('Status',r['incident_status'])])
    section('02 / Infrastructure',[('Name',e['infrastructure']),('Type',e['infrastructure_type']),('Location',e['location']),('Country',e['country'] or 'Unknown'),('Sensor',e['sensor_id']),('Organisation',e['organisation']),('Contact',e['contact'])])
    section('03 / Technical evidence',[('Sensor source',e['sensor_source']),('Reference source',e['reference_source']),('Vertical reference',e['vertical_reference']),('Unit',e['unit']),('Comparable',e['measurements_comparable']),('Peak absolute deviation',None if e['peak_deviation'] is None else f"{e['peak_deviation']:.3f} {e['unit']}"),('Uncertainty',e['uncertainty'])])
    pts=e['measurements']; vals=[p[k] for p in pts for k in ('sensor','reference') if p[k] is not None]
    if e['measurements_comparable'] and vals:
        d=Drawing(495,155); lo=min(vals); hi=max(vals); span=hi-lo or 1; ts=[datetime.fromisoformat(p['time']).timestamp() for p in pts]; dt=max(ts)-min(ts) or 1
        for j in range(4):
            y=25+j*32; d.add(Line(46,y,475,y,strokeColor=colors.HexColor('#d8e2e9'))); d.add(String(0,y-3,f'{lo+span*j/3:.2f}',fontSize=8))
        for key,col in [('sensor','#1685ad'),('reference','#db852e')]:
            coords=[]
            for point,t in zip(pts,ts):
                if point[key] is None:
                    if len(coords)>1:d.add(PolyLine(coords,strokeColor=colors.HexColor(col),strokeWidth=2))
                    coords=[];continue
                x=46+429*(t-min(ts))/dt; y=25+96*(point[key]-lo)/span; coords.append((x,y));d.add(Circle(x,y,2,fillColor=colors.HexColor(col),strokeColor=None))
            if len(coords)>1:d.add(PolyLine(coords,strokeColor=colors.HexColor(col),strokeWidth=2))
        d.add(String(46,140,'Sensor',fontSize=9,fillColor=colors.HexColor('#1685ad')));d.add(String(125,140,'Independent reference',fontSize=9,fillColor=colors.HexColor('#db852e')));d.add(String(46,8,pts[0]['time'][11:19]+' UTC',fontSize=8));d.add(String(420,8,pts[-1]['time'][11:19]+' UTC',fontSize=8));story.append(d)
    else: story.append(p('Comparison chart unavailable: missing or unverified comparable data.'))
    if pts:
        data=[[p('Timestamp (UTC)'),p('Sensor'),p('Reference')]]+[[p(x['time']),p(x['sensor']),p(x['reference'])] for x in pts]
        table=Table(data,colWidths=[255,120,120],repeatRows=1);table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#dcecf0')),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#f2f6f8')]),('VALIGN',(0,0),(-1,-1),'TOP')]));story.append(table)
    section('04 / Impact and assessment',[('Confirmed impact',e['confirmed_impact']),('Potential impact',e['potential_impact']),('Suspected cause',e['suspected_cause']),('Cross-border impact',e['cross_border_impact']),('Indicators of compromise',e['indicators_of_compromise']),('Assessment',r['nis2_assessment']),('Rationale',r['assessment_rationale'])])
    section('05 / Reporting workflow',[('Destination',r['authority']['authority'] if r['authority'] else 'Country configuration required'),('Awareness timestamp',r['awareness_at']),('Submission status',r['submission_status']),*[(k.replace('_',' ').title(),v) for k,v in r['deadlines'].items()],('Notice',NOTICE)])
    for s in r['submissions']: story.append(p(f"{s['timestamp']} | {s['stage']} | {s['status']} | Receipt: {s['receipt_id'] or 'None'}"))
    section('06 / Timeline',[(x['time'],x['description']) for x in r['timeline']]);section('07 / Recommended actions',[(str(i+1),x) for i,x in enumerate(r['recommended_actions'])])
    def footer(c,d):
        c.setStrokeColor(colors.HexColor('#126779'));c.line(42,35,553,35);c.setFont('Helvetica',8);c.drawString(42,22,'LEVEL PROOF / DEMO ONLY');c.drawRightString(553,22,f'Page {d.page}')
    doc.build(story,onFirstPage=footer,onLaterPages=footer);return buf.getvalue()
