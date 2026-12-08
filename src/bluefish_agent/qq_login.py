"""Local NapCat login bridge; browser never receives WebUI credentials."""
import asyncio,hashlib,io,json,time
from pathlib import Path

class Login:
    def __init__(self,root):self.root=Path(root);self.token='';self.expires=0;self.lock=asyncio.Lock()
    async def call(self,action):
        from aiohttp import ClientSession,ClientTimeout
        async with self.lock:
            config=json.loads((self.root/'NapCat/napcat/config/webui.json').read_text('utf-8'))
            port=int(config.get('port',6099));base=f'http://127.0.0.1:{port}/api'
            async with ClientSession(trust_env=False,timeout=ClientTimeout(total=16)) as session:
                if time.monotonic()>self.expires:
                    digest=hashlib.sha256((config['token']+'.napcat').encode()).hexdigest()
                    async with session.post(base+'/auth/login',json={'hash':digest}) as response:value=await response.json()
                    self.token=(value.get('data') or {}).get('Credential','')
                    if not self.token:raise ValueError('QQ本机登录服务认证失败，请检查NapCat WebUI')
                    self.expires=time.monotonic()+1800
                async with session.post(base+'/QQLogin/'+action,json={},headers={'Authorization':'Bearer '+self.token}) as response:value=await response.json()
                if value.get('code')!=0:
                    self.expires=0
                    raise ValueError('QQ登录接口未确认成功，请查看NapCat登录页面')
                return value.get('data') or {}
    async def status(self):
        data=await self.call('CheckLoginStatus')
        return {k:data.get(k) for k in ('isLogin','isOffline','loginPhase','qrLoginAccepted','coreReady','loginError')}
    async def image(self):
        import qrcode
        import qrcode.image.svg
        data=await self.call('CheckLoginStatus');url=data.get('qrcodeurl')
        if data.get('isLogin') or not isinstance(url,str) or not url.startswith('https://txz.qq.com/'):raise ValueError('当前已登录或没有可用二维码')
        def render():
            output=io.BytesIO();qrcode.make(url,image_factory=qrcode.image.svg.SvgPathImage,box_size=8,border=4).save(output);return output.getvalue()
        return await asyncio.to_thread(render)
