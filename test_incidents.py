import json, tempfile, unittest, threading
from pathlib import Path
from urllib.request import urlopen, Request
from incident_reports import IncidentStore, demo_event, make_pdf, month_later, ASSESSMENTS
from server import create_server

class TestIncidents(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'test.db';self.store=IncidentStore(self.path)
    def tearDown(self):self.tmp.cleanup()
    def test_normal(self):self.assertIsNone(self.store.record_event({'event_id':'normal','level':'INFO'}));self.assertEqual(self.store.list(),[])
    def test_demo(self):
        r=self.store.record_event(demo_event());self.assertEqual(r['severity'],'CRITICAL');self.assertEqual(r['nis2_assessment'],ASSESSMENTS[2]);self.assertEqual(r['submission_status'],'SIMULATED_SENT');self.assertTrue(r['submissions'][0]['receipt_id'].startswith('DEMO-'));self.assertTrue(make_pdf(r).startswith(b'%PDF'))
    def test_duplicate_and_persistence(self):
        e=demo_event();r=self.store.record_event(e);s=IncidentStore(self.path);self.assertEqual(s.record_event(e),r);self.assertEqual(len(s.list()),1)
    def test_missing(self):
        r=self.store.record_event({'event_id':'missing','level':'ERROR','category':'Missing Sensor Data'});self.assertIsNone(r['event']['peak_deviation']);self.assertEqual(r['submissions'],[])
    def test_discrepancy_not_attack(self):
        e=demo_event();e['cyber_relevance']=False;e['significant_impact']=False;r=self.store.record_event(e);self.assertEqual(r['severity'],'CRITICAL');self.assertEqual(r['nis2_assessment'],ASSESSMENTS[1]);self.assertEqual(r['submissions'],[])
    def test_unaligned(self):
        e=demo_event();e['measurements_comparable']=False;r=self.store.record_event(e);self.assertIsNone(r['event']['peak_deviation'])
    def test_country(self):
        e=demo_event();e['country']='ZZ';r=self.store.record_event(e);self.assertEqual(r['submission_status'],'CONFIGURATION_REQUIRED');self.assertFalse(r['submissions'])
    def test_failure_retry(self):
        self.store.config['simulate_failure']=True;r=self.store.record_event(demo_event());self.assertEqual(r['submission_status'],'SIMULATED_FAILED');self.store.config['simulate_failure']=False;r=self.store.update(r['incident_id'],'simulate','Early Warning');self.assertEqual(r['submission_status'],'SIMULATED_SENT');self.assertEqual(len(r['submissions']),2)
    def test_lifecycle(self):
        r=self.store.record_event(demo_event());rid=r['incident_id'];r=self.store.update(rid,'simulate','Incident Notification');self.assertIsNotNone(r['deadlines']['final_report_demo']);self.assertEqual(self.store.update(rid,'simulate','Incident Notification'),r);self.store.update(rid,'status','RESOLVED');r=self.store.update(rid,'simulate','Final Report');self.assertEqual(r['version'],4);self.assertEqual(len(self.store.versions(rid)),4)
    def test_deadline(self):self.assertEqual(month_later('2024-01-31T00:00:00+00:00'),'2024-02-29T00:00:00+00:00')
    def test_validation(self):
        e=demo_event();e['measurements'][0]['sensor']=float('nan');self.assertRaises(ValueError,self.store.record_event,e)
    def test_http(self):
        server=create_server(0,self.store);t=threading.Thread(target=server.serve_forever,daemon=True);t.start();base='http://127.0.0.1:'+str(server.server_port)
        try:
            self.assertIn(b'Incident Reports',urlopen(base+'/incident-reports').read());req=Request(base+'/api/events',data=json.dumps(demo_event()).encode(),headers={'Content-Type':'application/json'});r=json.load(urlopen(req));path=base+'/api/reports/'+r['incident_id'];self.assertEqual(json.load(urlopen(path+'/json')),r);self.assertTrue(urlopen(path+'/pdf').read().startswith(b'%PDF'));self.assertEqual(len(json.load(urlopen(base+'/api/reports'))),1)
        finally:server.shutdown();server.server_close();t.join()

if __name__=='__main__':unittest.main()
