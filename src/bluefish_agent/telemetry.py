from contextlib import contextmanager
from pathlib import Path
import json,time,uuid,threading,os
_OTEL=None
_OTEL_LOCK=threading.RLock()

class Tracer:
    """Metadata-only local traces. Message text, arguments and outputs are excluded."""
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True);self.lock=threading.Lock()
        self.otel=configure_otel(os.environ['BLUEFISH_OTLP_ENDPOINT']) if os.environ.get('BLUEFISH_OTLP_ENDPOINT') else None
    @contextmanager
    def span(self,name,trace_id=None,**attributes):
        allowed={k:v for k,v in attributes.items() if k in ('task_id','step','tool','attempt','input_tokens','output_tokens','result_count','backend')}
        start=time.perf_counter();record={'trace_id':trace_id or uuid.uuid4().hex,'span_id':uuid.uuid4().hex,'name':name,'started':time.time(),**allowed}
        from contextlib import nullcontext
        try:
            with self.otel.start_as_current_span(name,attributes=allowed) if self.otel else nullcontext():yield record
        except BaseException as e:record['status']='error';record['error_type']=type(e).__name__;raise
        else:record['status']='ok'
        finally:
            record['duration_ms']=round((time.perf_counter()-start)*1000,3)
            with self.lock:
                with self.path.open('a',encoding='utf-8') as file:file.write(json.dumps(record,ensure_ascii=False)+'\n')

def configure_otel(endpoint):
    """Opt-in OTLP exporter. No chat payloads are exported by this module."""
    global _OTEL
    with _OTEL_LOCK:
        if _OTEL is not None:return _OTEL
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider=TracerProvider();provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)));trace.set_tracer_provider(provider)
        _OTEL=trace.get_tracer('bluefish-agent')
        return _OTEL
