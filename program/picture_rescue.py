"""Local continuous picture timing rescue; never moves audio or subtitles."""
import bisect
import numpy as np
from scipy.interpolate import PchipInterpolator

MAX_SPEED = 1.5


def _peak(mapping, anchors):
    return max(float(np.max(mapping.derivative()(np.linspace(a, b, 11))))
               for a, b in zip(anchors, anchors[1:]))


class LinearPictureTimeline:
    """Continuous source clock with bounded rate and no skipped frames."""
    def __init__(self, target, source):
        self.target, self.source = target, source
        self.rates = [(b-a)/(y-x) for a,b,x,y in zip(source,source[1:],target,target[1:])]

    def __call__(self, time):
        def at(t):
            i = min(len(self.rates)-1,max(0,bisect.bisect_right(self.target,t)-1))
            return self.source[i]+(t-self.target[i])*self.rates[i]
        if np.ndim(time):return np.asarray([at(float(v)) for v in np.asarray(time).flat]).reshape(np.shape(time))
        return at(float(time))

    def derivative(self):
        def rate(time):
            def at(t):return self.rates[min(len(self.rates)-1,max(0,bisect.bisect_right(self.target,t)-1))]
            if np.ndim(time):return np.asarray([at(float(v)) for v in np.asarray(time).flat]).reshape(np.shape(time))
            return at(float(time))
        return rate


def rescue(source, target, source_duration, target_duration, baseline):
    """Keep as many true sentence anchors as possible, borrowing neighbouring time.

    A path through anchors minimizes removed anchors, then the squared size of
    merged windows. No frame is dropped and each retained anchor is exact.
    Impossible total duration is sent to the existing safe-cut/manual-review path.
    """
    tx = [0.] + [float(c[1]) for c in target[1:]] + [float(target_duration)]
    sx = [0.] + [float(c[1]) for c in source[1:]] + [float(source_duration)]
    audit = {'level':1,'status':'normal','affected_cues':[],'review_required':False}
    if _peak(baseline, tx) <= MAX_SPEED + 1e-6:return baseline,tx,audit
    if sx[-1]/tx[-1] > MAX_SPEED + 1e-6:
        audit.update(level=6,status='manual_review_required',review_required=True,
                     reason='总画面超过自然播放速度上限；须核对安全剪辑区间')
        return baseline,tx,audit
    n=len(tx);cost=[None]*n;parent=[None]*n;cost[0]=(0,0)
    for j in range(1,n):
        for i in range(j):
            if cost[i] is None or (sx[j]-sx[i])/(tx[j]-tx[i]) > MAX_SPEED+1e-6:continue
            missing=j-i-1
            candidate=(cost[i][0]+missing,cost[i][1]+missing*missing)
            if cost[j] is None or candidate<cost[j]:cost[j],parent[j]=candidate,i
    if cost[-1] is None:
        audit.update(level=6,status='manual_review_required',review_required=True,
                     reason='无连续且不超速的画面路径；须核对画面剪辑')
        return baseline,tx,audit
    active=[];j=n-1
    while j is not None:active.append(j);j=parent[j]
    active.reverse();x=[tx[i] for i in active];y=[sx[i] for i in active]
    smooth=PchipInterpolator(x,y)
    if _peak(smooth,x)<=MAX_SPEED+1e-6:result=smooth;shape='smooth'
    else:result=LinearPictureTimeline(x,y);shape='continuous_bounded_linear'
    removed=[i for i in range(1,n-1) if i not in active]
    audit.update(level=3 if max((b-a-1 for a,b in zip(active,active[1:])),default=0)<=1 else 4,
                 status='local_picture_borrow',affected_cues=[source[i][0] for i in removed],
                 merged_windows=[{'from_cue':source[a][0],'to_cue':source[min(b,len(source)-1)][0],
                                  'output_start':tx[a],'output_end':tx[b]}
                                 for a,b in zip(active,active[1:]) if b>a+1],
                 interpolation=shape,review_required=bool(removed))
    return result,x,audit
