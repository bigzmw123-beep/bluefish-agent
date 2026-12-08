"""Metric definitions shared by benchmarks; unknown usage is never reported as zero."""
import math
def wilson(success,total,z=1.96):
    if not total:return None
    p=success/total;denom=1+z*z/total
    center=(p+z*z/(2*total))/denom
    margin=z*math.sqrt(p*(1-p)/total+z*z/(4*total*total))/denom
    return [max(0,center-margin),min(1,center+margin)]
def rate(success,total):return {'success':success,'total':total,'rate':success/total if total else None,'wilson_95':wilson(success,total)}
def percentile(values,p):
    if not values:return None
    v=sorted(values);pos=(len(v)-1)*p;low=math.floor(pos);high=math.ceil(pos)
    return v[low]+(v[high]-v[low])*(pos-low)
def timings(values):return {'samples':len(values),'p50_ms':percentile(values,.5),'p95_ms':percentile(values,.95)}
