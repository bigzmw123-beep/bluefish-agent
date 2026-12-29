"""Shared pacing and short verified-identity cache for the background channel."""
import hashlib
import threading
import time
from .feishu_reader import LarkCLI, RateLimited
from .feishu_sender import SendingCLI


class RequestBudget:
    def __init__(self, per_second=4):
        self.spacing=1/per_second
        self.next=0
        self.blocked=0
        self.lock=threading.Lock()

    def acquire(self):
        with self.lock:
            now=time.monotonic()
            slot=max(now,self.next,self.blocked)
            self.next=slot+self.spacing
        while True:
            with self.lock:
                remaining=max(slot,self.blocked)-time.monotonic()
            if remaining<=0:
                return
            time.sleep(min(remaining,.5))

    def backoff(self,seconds):
        with self.lock:
            self.blocked=max(self.blocked,time.monotonic()+seconds)


class PollingMixin:
    def __init__(self,*args,budget,**kwargs):
        super().__init__(*args,**kwargs)
        self.budget=budget
        self.cached=None
        self.checked=0
        self.account_lock=threading.Lock()

    def _execute(self,args):
        if args[0]!='auth':
            self.budget.acquire()
        try:
            return super()._execute(args)
        except RateLimited as exc:
            self.budget.backoff(exc.retry_after)
            raise

    def account(self):
        with self.account_lock:
            if self.cached and time.monotonic()-self.checked<30:
                # Local credential diagnostic every time: switching accounts never
                # reuses the previous cached identity; API still enforces access.
                status=self.call('auth','status','--json')
                data=status.get('data',status)
                user=data.get('identities',{}).get('user',{})
                uid=user.get('openId')
                fingerprint=hashlib.sha256((str(data.get('appId'))+':'+str(uid)).encode()).hexdigest()
                if data.get('identity')=='user' and fingerprint==self.cached[0] and user.get('available') is True:
                    return self.cached
            self.cached=super().account()
            self.checked=time.monotonic()
            return self.cached


class PollingCLI(PollingMixin,LarkCLI):
    pass


class PollingSendingCLI(PollingMixin,SendingCLI):
    pass
