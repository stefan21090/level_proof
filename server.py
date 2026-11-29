"""Local demo HTTP adapter. Never expose directly to the public internet."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from incident_reports import IncidentStore, ROOT, demo_event, make_pdf

class Handler(BaseHTTPRequestHandler):
    def respond(self,status,body,typ='application/json',filename=None):
        if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(status);self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','SAMEORIGIN')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; connect-src 'self'")
        if filename:self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
        self.end_headers();self.wfile.write(body)
    def valid_host(self):
        return self.headers.get('Host','') in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}')
    def do_GET(self):
        if not self.valid_host():return self.respond(403,{'error':'Local host required'})
        try:
            path=urlsplit(self.path).path;parts=path.strip('/').split('/')
            if path in ('/','/incident-reports'): return self.respond(200,(ROOT/'dashboard.html').read_bytes(),'text/html; charset=utf-8')
            if path=='/api/reports': return self.respond(200,self.server.store.list())
            if len(parts) in (3,4) and parts[:2]==['api','reports']:
                r=self.server.store.get(parts[2]);
                if not r:return self.respond(404,{'error':'Report not found'})
                if len(parts)==3:return self.respond(200,r)
                if parts[3]=='pdf':return self.respond(200,make_pdf(r),'application/pdf',r['incident_id']+'.pdf')
                if parts[3]=='json':return self.respond(200,r,'application/json',r['incident_id']+'.json')
                if parts[3]=='versions':return self.respond(200,self.server.store.versions(parts[2]))
            self.respond(404,{'error':'Not found'})
        except Exception:
            self.log_error('GET failed');self.respond(500,{'error':'Internal server error'})
    def do_POST(self):
        if not self.valid_host():return self.respond(403,{'error':'Local host required'})
        try:
            # Browser requests must be same-origin; CLI requests need no Origin.
            origin=self.headers.get('Origin');host=self.headers.get('Host','')
            if origin and origin != 'http://'+host:return self.respond(403,{'error':'Cross-origin requests not allowed'})
            if self.headers.get_content_type()!='application/json':return self.respond(415,{'error':'Use application/json'})
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=500_000:return self.respond(400,{'error':'Invalid request size'})
            data=json.loads(self.rfile.read(size));path=urlsplit(self.path).path;parts=path.strip('/').split('/')
            if not isinstance(data,dict):raise ValueError('Expected JSON object')
            if path=='/api/events':
                r=self.server.store.record_event(data);return self.respond(200,r or {'ignored':True})
            if path=='/api/demo':return self.respond(200,self.server.store.record_event(demo_event()))
            if len(parts)==4 and parts[:2]==['api','reports'] and parts[3]=='update':return self.respond(200,self.server.store.update(parts[2],data.get('action'),data.get('value')))
            self.respond(404,{'error':'Not found'})
        except KeyError:self.respond(404,{'error':'Report not found'})
        except (ValueError,TypeError,OverflowError) as e:self.respond(400,{'error':str(e)})
        except Exception:self.log_error('POST failed');self.respond(500,{'error':'Internal server error'})

def create_server(port=8765,store=None):
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler);server.store=store or IncidentStore();return server

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8765);args=parser.parse_args()
    server=create_server(args.port);print(f'Level Proof DEMO: http://127.0.0.1:{args.port}',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
