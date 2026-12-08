"""Authenticated local panel route; no export or cloud submission endpoint."""
from pathlib import Path
import asyncio

def register(app,root):
    from aiohttp import web
    from . import datasets
    folder=Path(root)/'BlueFish/data/engineering/evaluation'
    async def review(request):
        if request.method=='GET':
            if not (folder/'draft.json').exists():return web.json_response({'available':False})
            return web.json_response({'available':True,**await asyncio.to_thread(datasets.read,folder)})
        data=await request.json()
        if data.get('action')=='annotate':result=await asyncio.to_thread(datasets.annotate,folder,data['revision'],data['id'],data['review'])
        elif data.get('action')=='redact':result=await asyncio.to_thread(datasets.redact_case,folder,data['revision'],data['id'],data['question'],data['history'])
        elif data.get('action')=='freeze':result=await asyncio.to_thread(datasets.freeze,folder,data.get('name','real-v1'))
        else:raise ValueError('Unknown review action')
        return web.json_response(result)
    app.add_routes([web.get('/api/evaluation',review),web.post('/api/evaluation',review)])
