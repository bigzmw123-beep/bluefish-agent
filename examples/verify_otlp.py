"""Validate actual HTTP/protobuf export against a local capture collector."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import json,os,threading

def main(directory):
    received=[]
    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.rfile.read(int(self.headers['Content-Length'])))
            self.send_response(200);self.send_header('Content-Type','application/x-protobuf');self.end_headers()
        def log_message(self,*args):pass
    collector=ThreadingHTTPServer(('127.0.0.1',0),Collector)
    thread=threading.Thread(target=collector.serve_forever,daemon=True);thread.start()
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    os.environ['BLUEFISH_OTLP_ENDPOINT']=f'http://127.0.0.1:{collector.server_port}/v1/traces'
    from bluefish_agent.telemetry import Tracer
    from opentelemetry import trace
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    try:
        t=Tracer(directory/'trace.jsonl')
        with t.span('bluefish.otlp.acceptance',tool='synthetic.read',prompt='DO_NOT_EXPORT_PRIVATE_SENTINEL'):pass
        assert trace.get_tracer_provider().force_flush(timeout_millis=10000)
        assert received
        spans=[]
        for raw in received:
            assert b'DO_NOT_EXPORT_PRIVATE_SENTINEL' not in raw
            request=ExportTraceServiceRequest();request.ParseFromString(raw)
            spans.extend(span.name for resource in request.resource_spans for scope in resource.scope_spans for span in scope.spans)
        assert 'bluefish.otlp.acceptance' in spans
        result={'actual_otlp_http_protobuf_export':'passed','collector':'local capture server, not a deployed Jaeger/Grafana service','received_spans':len(spans),'private_sentinel_exported':False,'external_network_requests':0}
        (directory/'report.json').write_text(json.dumps(result,indent=2),'utf-8');print(json.dumps(result))
    finally:
        trace.get_tracer_provider().shutdown();collector.shutdown();collector.server_close()
if __name__=='__main__':main('bluefish-agent/artifacts/otlp-verification')
