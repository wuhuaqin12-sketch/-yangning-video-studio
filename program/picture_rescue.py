"""Conservative picture timing rescue; voice and cue timings are immutable."""
import numpy as np
from scipy.interpolate import PchipInterpolator

MAX_SPEED = 1.5


def _peak(mapping, anchors):
    return max(float(np.max(mapping.derivative()(np.linspace(a, b, 11))))
               for a, b in zip(anchors, anchors[1:]))


def rescue(source, target, source_duration, target_duration, baseline):
    """Return (mapping, anchors, audit). Preserve the baseline when it is safe.

    Removing an internal sentence anchor combines its adjacent picture intervals.
    All remaining anchors refer to real original picture and voice times. No
    subtitle timing is moved. The endpoint feasibility check prevents a false
    claim that an impossible overall speed can be repaired by interpolation.
    """
    tx = [0.] + [float(c[1]) for c in target[1:]] + [float(target_duration)]
    sx = [0.] + [float(c[1]) for c in source[1:]] + [float(source_duration)]
    audit = {'level': 1, 'status': 'normal', 'affected_cues': [], 'review_required': False}
    if _peak(baseline, tx) <= MAX_SPEED + 1e-6:
        return baseline, tx, audit
    if source_duration / target_duration > MAX_SPEED + 1e-6:
        audit.update(level=6, status='manual_review_required', review_required=True,
                     reason='原片总时长超过配音可自然容纳的长度，须确认可剪画面；不制造快进或虚假定位')
        return baseline, tx, audit
    # Level 3: combine only the interval(s) responsible for the excessive speed.
    active = list(range(len(tx)))
    removed = []
    while len(active) > 2:
        mapping = PchipInterpolator([tx[i] for i in active], [sx[i] for i in active])
        if _peak(mapping, [tx[i] for i in active]) <= MAX_SPEED + 1e-6:
            audit.update(level=3, status='merged_adjacent_picture',
                         affected_cues=[source[i][0] for i in removed])
            return mapping, [tx[i] for i in active], audit
        options = []
        for pos in range(1, len(active)-1):
            candidate = active[:pos] + active[pos+1:]
            trial = PchipInterpolator([tx[i] for i in candidate], [sx[i] for i in candidate])
            options.append((_peak(trial, [tx[i] for i in candidate]), pos))
        best, pos = min(options)
        current = _peak(mapping, [tx[i] for i in active])
        if best >= current - 1e-6:
            break
        removed.append(active.pop(pos))
    # Level 5: an entire semantic segment can borrow picture time across cues.
    # Without a verified semantic boundary, use the full body only at level 6.
    mapping = PchipInterpolator([tx[0], tx[-1]], [sx[0], sx[-1]])
    audit.update(level=6, status='global_picture_review', review_required=True,
                 affected_cues=[c[0] for c in source],
                 reason='全局连续画面保持正常速度范围；逐句画面对应须人工复核')
    return mapping, [tx[0], tx[-1]], audit
