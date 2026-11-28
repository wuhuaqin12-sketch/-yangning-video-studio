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

class LocalBorrowTests(unittest.TestCase):
    def test_multiple_bad_intervals_keep_distant_sentence_anchor(self):
        source=[(i, float(i-1), float(i), str(i)) for i in range(1,7)]
        target=[(1,0.,.8,'1'),(2,.8,1.1,'2'),(3,1.1,2.,'3'),
                (4,3.,4.,'4'),(5,4.,5.,'5'),(6,5.,6.,'6')]
        x=[0.]+[c[1] for c in target[1:]]+[7.]
        y=[0.]+[c[1] for c in source[1:]]+[6.]
        baseline=PchipInterpolator(x,y)
        mapping,anchors,audit=rescue(source,target,6.,7.,baseline)
        self.assertLessEqual(_peak(mapping,anchors),MAX_SPEED+1e-6)
        self.assertIn(4.,anchors)
        self.assertTrue(audit['review_required'])
        self.assertNotEqual(audit['level'],6)
        self.assertAlmostEqual(mapping(7.),6.)

    def test_semantic_level_only_after_short_local_windows_fail(self):
        x=[0,.1,.2,.3,5.];y=[0.,1.,2.,3.,4.]
        source=[(i+1,float(i),i+.05,str(i)) for i in range(4)]
        voice=[(i+1,x[i],x[i]+.05,str(i)) for i in range(4)]
        mapping,anchors,audit=rescue(source,voice,4.,5.,PchipInterpolator(x,y))
        self.assertEqual(audit['level'],5)
        self.assertLessEqual(_peak(mapping,anchors),MAX_SPEED+1e-6)

    def test_level_four_borrows_only_two_neighbouring_intervals(self):
        x=[0,.1,.2,3.,4.];y=[0.,1.,2.,3.,4.]
        source=[(i+1,float(i),i+.05,str(i)) for i in range(4)]
        voice=[(i+1,x[i],x[i]+.05,str(i)) for i in range(4)]
        mapping,anchors,audit=rescue(source,voice,4.,4.,PchipInterpolator(x,y))
        self.assertEqual(audit['level'],4)
        self.assertEqual(audit['affected_cues'],[2,3])
        self.assertLessEqual(_peak(mapping,anchors),MAX_SPEED+1e-6)

    def test_global_level_only_when_semantic_boundary_blocks_local(self):
        x=[0,.1,.8,.9,5.];y=[0.,1.,2.,3.,4.]
        source=[(i+1,float(i),i+.05,str(i)) for i in range(4)]
        voice=[(i+1,x[i],x[i]+.05,str(i)) for i in range(4)]
        mapping,anchors,audit=rescue(source,voice,4.,5.,PchipInterpolator(x,y))
        self.assertEqual(audit['level'],6)
        self.assertEqual(audit['status'],'global_picture_review')
        self.assertTrue(audit['review_required'])
        self.assertLessEqual(_peak(mapping,anchors),MAX_SPEED+1e-6)
