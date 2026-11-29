import json,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
import multilingual as m
import workflow
class MultiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.p=Path(self.temp.name);self.f=self.p/'file';self.f.touch()
    def test_languages_reuse_original_srt(self):
        for lang in m.LANGUAGES:
            options={'cantonese_alignment':'direct'} if lang=='yue' else {}
            job=workflow.normalize(dict(language=lang,alignment='auto',source_srt=str(self.f),video=str(self.f),audio=str(self.f),output=str(self.p),**options))
            self.assertEqual(job['alignment'],'multi');self.assertEqual(job['target_srt'],str(self.f))
    def test_words_and_reference_times(self):
        display=[(6,14.,16.,'SRT 正式字幕'),(7,16.,18.,'下一句')]
        located=[(6,13.3,15.4,'临时转写'),(7,16.26,17.62,'不同参考文字')]
        self.assertEqual(m.keep_display_subtitles(display,located),
                         [(6,13.3,15.4,'SRT 正式字幕'),(7,16.26,17.62,'下一句')])
        with self.assertRaises(ValueError):m.keep_display_subtitles(display,located[:1])
        for text in ('目を覚ましてください。','Réveillez-vous maintenant.','Bitte wachen Sie auf.'):
            cues=[(1,20,30,text)]
            result={'segments':[{'words':[dict(word=text,start=1.,end=2.)]}]}
            a,r,i=m.validate(cues,result,3)
            self.assertEqual(a,[(1,1.,2.,text)]);self.assertEqual(i,[1])
    def test_japanese_subword_groups_preserve_characters(self):
        result={'segments':[{'words':[dict(word='お',start=1,end=1),dict(word='電話',start=1,end=2),dict(word='。',start=2,end=2)]}]}
        a,r,i=m.validate([(1,40,50,'お電話。')],result,3,join_subwords=True)
        self.assertEqual(r,[dict(word='お電話。',start=1,end=2)])
        with self.assertRaises(ValueError):m.validate([(1,0,1,'お')],{'segments':[{'words':[dict(word='お',start=1,end=1)]}]},3,join_subwords=True)
    def test_bad_results_rejected(self):
        cue=[(1,10,20,'Bonjour')]
        for result in ({'segments':[]},{'segments':[{'words':[]}]},{'segments':[{'words':[dict(word='Bonjour',start=0,end=0)]}]},{'segments':[{'words':[dict(word='Bonjour',start=0,end=5)]}]},{'segments':[{'words':[dict(word='wrong',start=0,end=1)]}]},{'segments':[{'words':[dict(word='Bonjour',start=float('nan'),end=1)]}]}):
            with self.assertRaises(ValueError):m.validate(cue,result,3)
    def test_overlap_rejected(self):
        with self.assertRaises(ValueError):m.validate([(1,0,1,'bon jour')],{'segments':[{'words':[dict(word='bon',start=0,end=1),dict(word=' jour',start=.8,end=2)]}]},3)
    def test_wrapper_keeps_japanese_and_ignores_old_times(self):
        def worker(req,folder,cancel,progress):
            data=json.loads(req.read_text(encoding='utf8'));self.assertEqual(data['text'],'おはようございます。')
            (folder/'multilingual_result.json').write_text(json.dumps({'segments':[{'words':[dict(word=data['text'],start=.5,end=2)]}]}))
        with patch.object(m,'_worker_run',side_effect=worker):
            result=m.align([(1,80,90,'おはようございます。')],self.f,self.p,threading.Event(),lambda s:None,'ja',3)
        self.assertEqual(result[0][1:3],(.5,2.));self.assertTrue((self.p/'words.json').exists())
    def test_indonesian_reference_uses_model_not_old_times(self):
        from engine import playback_speed
        def worker(req,folder,cancel,progress):
            data=json.loads(req.read_text(encoding='utf8'))
            self.assertEqual(data['language'],'id')
            self.assertEqual(data['text'],'Pikiran pertama pada dasarnya tenang.')
            self.assertNotIn('start',data)
            (folder/'multilingual_result.json').write_text(json.dumps({'segments':[{'words':[dict(word=data['text'],start=.5,end=3.)]}]}),encoding='utf8')
        job=workflow.normalize(dict(language='id',alignment='auto',source_srt=str(self.f),video=str(self.f),audio=str(self.f),output=str(self.p)))
        self.assertEqual(job['alignment'],'multi');self.assertEqual(job['target_srt'],str(self.f))
        self.assertEqual(playback_speed(job),1.0)
        with patch.object(m,'_worker_run',side_effect=worker):
            result=m.align([(1,60,70,'Pikiran pertama pada dasarnya tenang.')],self.f,self.p,threading.Event(),lambda s:None,'id',4.)
        self.assertEqual(result[0][1:3],(.5,3.))
        self.assertEqual(result[0][3],'Pikiran pertama pada dasarnya tenang.')
        self.assertEqual(json.loads((self.p/'words.json').read_text(encoding='utf8'))['language'],'id')

    def test_cantonese_uses_chinese_acoustic_backend(self):
        def worker(req,folder,cancel,progress):
            data=json.loads(req.read_text(encoding='utf8'))
            self.assertEqual(data['language'],'zh')
            self.assertEqual(data['text'],'般若波羅蜜。')
            (folder/'multilingual_result.json').write_text(json.dumps({'segments':[{'words':[dict(word='般若波羅蜜。',start=.5,end=2.)]}]}),encoding='utf8')
        with patch.object(m,'_worker_run',side_effect=worker):
            result=m.align([(1,20,30,'般若波羅蜜。')],self.f,self.p,threading.Event(),lambda s:None,'yue',3.)
        self.assertEqual(result[0][1:3],(.5,2.))
        self.assertEqual(json.loads((self.p/'words.json').read_text(encoding='utf8'))['language'],'yue')

    def test_french_segment_repartition(self):
        cues=[(1,20,30,'Vous êtes assis ici.'),(2,30,40,'Votre esprit s’arrête.')]
        result={'segments':[{'words':[{'word':'Vous êtes ', 'start':0.2,'end':1.0}]},
            {'words':[{'word':'assis ici.', 'start':1.1,'end':1.8}]},
            {'words':[{'word':'Votre esprit s’arrête.', 'start':2.0,'end':3.1}]}]}
        aligned,_,_=m.validate(cues,result,4)
        self.assertEqual(len(aligned),2)
        self.assertEqual(aligned[1][1:3],(2.0,3.1))

    def test_collapsed_french_words_do_not_pass_as_real_cue_time(self):
        words=[dict(word=w,start=1.0 if n else .5,end=1.0) for n,w in
               enumerate(['Parce',' que',' vous',' êtes',' soit',' attachés',' à',' ce'])]
        with self.assertRaisesRegex(ValueError,'词级定位大量零时长'):
            m.validate([(6,14.1,16.133,'Parce que vous êtes soit attachés à ce')],
                       {'segments':[{'words':words}]},3.,join_subwords=True)

    def test_zero_duration_retries_neighbours_without_source_times(self):
        cues=[(1,40,41,'Bonjour.'),(2,41,42,'Vous êtes ici.'),(3,42,43,'Merci.')]
        requests=[]
        def worker(req,folder,cancel,progress):
            data=json.loads(req.read_text(encoding='utf8'));requests.append(data)
            if len(requests)==1:
                segments=[{'words':[dict(word='Bonjour.',start=.2,end=.8)]},
                          {'words':[dict(word='Vous êtes ici.',start=1.,end=1.)]},
                          {'words':[dict(word='Merci.',start=2.,end=2.5)]}]
            else:
                self.assertEqual(data['text'],'Bonjour. Vous êtes ici. Merci.')
                segments=[{'words':[dict(word='Bonjour.',start=.2,end=.8),
                                    dict(word=' Vous',start=1.,end=1.3),
                                    dict(word=' êtes',start=1.3,end=1.6),
                                    dict(word=' ici.',start=1.6,end=1.9),
                                    dict(word=' Merci.',start=2.,end=2.5)]}]
            (folder/'multilingual_result.json').write_text(json.dumps({'segments':segments}),encoding='utf8')
        with patch.object(m,'_worker_run',side_effect=worker):
            aligned=m.align(cues,self.f,self.p,threading.Event(),lambda s:None,'fr',3.)
        self.assertEqual(len(requests),2)
        self.assertEqual(requests[0]['audio'],requests[1]['audio'])
        self.assertEqual(aligned[1][1:3],(1.,1.9))
        self.assertTrue((self.p/'alignment_retry/multilingual_result.json').exists())

    def test_local_original_audio_window_rescues_failed_merge(self):
        cues=[(1,40,41,'Bonjour.'),(2,41,42,'Vous êtes ici.'),(3,42,43,'Merci.'),
              (4,43,44,'Au revoir.')]
        requests=[];commands=[]
        def worker(req,folder,cancel,progress):
            data=json.loads(req.read_text(encoding='utf8'));requests.append(data)
            if len(requests)<3:
                segments=[{'words':[dict(word='Bonjour.',start=1.,end=1.8)]},
                          {'words':[dict(word='Vous êtes ici.',start=1.9,end=1.9)]},
                          {'words':[dict(word='Merci.',start=3.,end=3.7)]},
                          {'words':[dict(word='Au revoir.',start=4.,end=4.6)]}]
            else:
                self.assertEqual(data['text'],'Bonjour.\nVous êtes ici.\nMerci.')
                self.assertTrue(data['audio'].endswith('voice_window.wav'))
                segments=[{'words':[dict(word='Bonjour.',start=.25,end=1.05)]},
                          {'words':[dict(word='Vous êtes ici.',start=1.15,end=2.0)]},
                          {'words':[dict(word='Merci.',start=2.25,end=2.95)]}]
            (folder/'multilingual_result.json').write_text(json.dumps({'segments':segments}),encoding='utf8')
        def ffmpeg(args,cancel):commands.append(args)
        with patch.object(m,'_worker_run',side_effect=worker),patch.object(m,'run',side_effect=ffmpeg):
            aligned=m.align(cues,self.f,self.p,threading.Event(),lambda s:None,'fr',5.)
        self.assertEqual(len(requests),3)
        self.assertAlmostEqual(aligned[1][1],1.9)
        self.assertAlmostEqual(aligned[1][2],2.75)
        self.assertEqual(aligned[1][3],'Vous êtes ici.')
        self.assertEqual(aligned[3][1:3],(4.,4.6))
        self.assertEqual(commands[0][0],m.executable('ffmpeg'))
        diagnosis=json.loads((self.p/'alignment_diagnostics.json').read_text(encoding='utf8'))
        self.assertEqual(diagnosis['rescue']['method'],'local_audio_realign')
        self.assertTrue(diagnosis['rescue']['review_required'])

    def test_unreliable_neighbours_stop_without_made_up_times(self):
        cues=[(1,0,1,'A.'),(2,1,2,'B.'),(3,2,3,'C.')]
        def worker(req,folder,cancel,progress):
            segments=[{'words':[dict(word='A.',start=.1,end=.1)]},
                      {'words':[dict(word='B.',start=.5,end=.5)]},
                      {'words':[dict(word='C.',start=.8,end=.8)]}]
            (folder/'multilingual_result.json').write_text(json.dumps({'segments':segments}),encoding='utf8')
        with patch.object(m,'_worker_run',side_effect=worker),patch.object(m,'run') as cut:
            with self.assertRaisesRegex(ValueError,'定位诊断'):
                m.align(cues,self.f,self.p,threading.Event(),lambda s:None,'fr',3.)
        cut.assert_not_called()

    def test_collapsed_cluster_expands_to_nearest_trusted_anchors(self):
        cues=[(i,10*i,10*i+1,text) for i,text in enumerate(
            ['One.','Two three four five.','Repeated line.','Next line.','Last.'],1)]
        original={'segments':[
            {'words':[dict(word='One.',start=1.,end=1.8)]},
            {'words':[dict(word=w,start=2. if j else 1.9,end=2. if j else 2.)
                      for j,w in enumerate(('Two ','three ','four ','five.'))]},
            {'words':[dict(word='Repeated line.',start=2.,end=2.)]},
            {'words':[dict(word='Next line.',start=2.,end=2.)]},
            {'words':[dict(word='Last.',start=5.,end=5.8)]}]}
        calls=[]
        def worker(req,folder,cancel,progress):
            data=json.loads(req.read_text(encoding='utf8'));calls.append(data)
            result=original if len(calls)<3 else {'segments':[
                {'words':[dict(word='One.',start=.25,end=1.05)]},
                {'words':[dict(word='Two three four five.',start=1.25,end=2.)]},
                {'words':[dict(word='Repeated line.',start=2.25,end=2.8)]},
                {'words':[dict(word='Next line.',start=3.1,end=3.8)]},
                {'words':[dict(word='Last.',start=4.25,end=5.05)]}]}
            (folder/'multilingual_result.json').write_text(json.dumps(result),encoding='utf8')
        with patch.object(m,'_worker_run',side_effect=worker),patch.object(m,'run'):
            located=m.align(cues,self.f,self.p,threading.Event(),lambda s:None,'id',7.)
        self.assertEqual(len(calls),3)
        self.assertEqual(len(calls[-1]['text'].splitlines()),5)
        self.assertEqual(located[2][1:3],(3.,3.55))
        self.assertEqual(located[3][3],'Next line.')

    def test_stop_worker(self):
        stop=threading.Event();stop.set()
        with self.assertRaises(m.Cancelled):m._worker_run(self.f,self.p,stop,lambda s:None)
if __name__=='__main__':unittest.main(verbosity=2)
