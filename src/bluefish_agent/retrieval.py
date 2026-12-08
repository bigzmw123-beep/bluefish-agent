"""Independent dual-route fusion: lexical-only candidates cannot be lost to vector top-K."""
import math

def reciprocal_rank_fusion(*rankings,k=60,limit=8):
    scores={};items={}
    for ranking in rankings:
        seen=set()
        for rank,item in enumerate(ranking,1):
            ident=item['id']
            if ident in seen:continue
            seen.add(ident);items[ident]=item;scores[ident]=scores.get(ident,0)+1/(k+rank)
    return [{**items[i],'fusion_score':score} for i,score in sorted(scores.items(),key=lambda x:(-x[1],x[0]))[:limit]]

def recall_at_k(expected,actual,k):return len(set(expected)&set(actual[:k]))/len(set(expected)) if expected else float(not actual[:k])
def reciprocal_rank(expected,actual):return next((1/i for i,v in enumerate(actual,1) if v in expected),0)

class VersionedCache:
    """Corpus revision and permissions are part of every cache key."""
    def __init__(self,capacity=128):self.values={};self.capacity=capacity
    def get(self,scope,revision,query,filters=()):return self.values.get((scope,revision,query,tuple(filters)))
    def put(self,scope,revision,query,value,filters=()):
        if len(self.values)>=self.capacity:self.values.pop(next(iter(self.values)))
        self.values[(scope,revision,query,tuple(filters))]=value
