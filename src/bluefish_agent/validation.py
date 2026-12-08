"""Bounded generation repair runs before side effects, never around tool execution."""
import asyncio,json,re
from dataclasses import dataclass

class InvalidOutput(ValueError):
    def __init__(self,code):self.code=code;super().__init__(code)

class OutputRejected(ValueError):
    def __init__(self,errors):self.errors=errors;super().__init__('model_output_rejected')

@dataclass(frozen=True)
class Validated:
    value:object
    attempts:int
    errors:tuple

def json_object(raw):
    if not isinstance(raw,str) or not raw.strip():raise InvalidOutput('empty_response')
    if len(raw)>32768:raise InvalidOutput('response_too_large')
    raw=re.sub(r'^```(?:json)?\s*|\s*```$','',raw.strip())
    try:value=json.loads(raw)
    except json.JSONDecodeError:raise InvalidOutput('invalid_json') from None
    if not isinstance(value,dict):raise InvalidOutput('expected_object')
    return value

async def generate_validated(generate,validate,max_attempts=2,timeout=45):
    if not 1<=max_attempts<=3 or not 0<timeout<=90:raise ValueError('Invalid generation bounds')
    errors=[]
    for attempt in range(max_attempts):
        try:
            raw=await asyncio.wait_for(generate(tuple(errors)),timeout)
            value=validate(raw)
        except InvalidOutput as exc:errors.append(exc.code)
        except (TimeoutError,ConnectionError):errors.append('generation_transport_error')
        else:return Validated(value,attempt+1,tuple(errors))
    raise OutputRejected(tuple(errors))
