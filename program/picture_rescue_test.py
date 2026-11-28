import unittest
from scipy.interpolate import PchipInterpolator
from picture_rescue import rescue, _peak, MAX_SPEED

class PictureRescueTests(unittest.TestCase):
    def check(self, source, target, sd, td):
        x=[0.]+[c[1] for c in target[1:]]+[td]
        y=[0.]+[c[1] for c in source[1:]]+[sd]
        base=PchipInterpolator(x,y)
        return base,rescue(source,target,sd,td,base)
    def test_normal_preserves_exact_mapping(self):
        s=[(1,0,1,'a'),(2,1,2,'b')]
        base,(mapping,anchors,audit)=self.check(s,s,2,2)
        self.assertIs(mapping,base)
        self.assertEqual(audit['level'],1)
    def test_short_middle_uses_real_audio_without_moving_subtitles(self):
        s=[(1,0,1,'a'),(2,1,2,'b'),(3,4,5,'c'),(4,5,6,'d')]
        t=[(1,0,1,'a'),(2,1,1.2,'b'),(3,1.3,3,'c'),(4,4,5,'d')]
        base,(mapping,anchors,audit)=self.check(s,t,6,6)
        self.assertGreater(_peak(base,[0,1,1.3,4,6]),MAX_SPEED)
        self.assertLessEqual(_peak(mapping,anchors),MAX_SPEED+1e-6)
        self.assertGreater(audit['level'],1)
        self.assertEqual([c[1:3] for c in t],[(0,1),(1,1.2),(1.3,3),(4,5)])
    def test_impossible_total_requests_review(self):
        s=[(1,0,3,'a')];t=[(1,0,1,'a')]
        _,(_,_,audit)=self.check(s,t,3,1)
        self.assertEqual(audit['status'],'manual_review_required')
