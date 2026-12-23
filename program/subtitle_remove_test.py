import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image
from media import Cancelled, executable, probe, run
from project_vnext import file_digest
from sequence_vnext import ff
from subtitle_remove import normalize_regions, remove_subtitles


def fixture(folder,duration=16,audio=True):
    folder=Path(folder)
    picture=np.full((180,320,3),155,np.uint8)
    for y in (42,143):
        cv2.putText(picture,'TEST',(90,y),cv2.FONT_HERSHEY_SIMPLEX,.7,(0,0,0),5)
        cv2.putText(picture,'TEST',(90,y),cv2.FONT_HERSHEY_SIMPLEX,.7,(255,255,255),1)
    cv2.rectangle(picture,(20,72),(70,100),(50,50,50),-1)
    Image.fromarray(picture[:,:,::-1]).save(folder/'fixture.png')
    source=folder/'original.mp4'
    args=['-loop','1','-i',folder/'fixture.png']
    if audio:args+=['-f','lavfi','-i',f'sine=frequency=440:sample_rate=44100:duration={duration}']
    ff([*args,'-t',duration,'-r',30,'-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',source],threading.Event())
    return source


class SubtitleOnlyTests(unittest.TestCase):
    def test_multiple_full_width_bands_merge_only_overlap(self):
        self.assertEqual(normalize_regions([(70,115,20,20),(9,120,10,25),(5,10,10,40)],320,180),
                         [(0,10,320,40),(0,115,320,30)])
        for rows in ([],[(0,-1,1,10)],[(0,170,1,20)]):
            with self.assertRaises(ValueError):normalize_regions(rows,320,180)

    def test_preview_and_full_export_without_srt_preserve_source_audio_and_shape(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=fixture(root);cancel=threading.Event()
            digest=file_digest(source)
            rows=[(90,12,100,40),(90,115,100,38)]
            preview=remove_subtitles(source,rows,root,cancel,preview=True,start=.5)
            self.assertTrue(Path(preview['path']).is_file())
            self.assertAlmostEqual(float(probe(preview['path'],cancel)['format']['duration']),15,delta=.12)
            output=remove_subtitles(source,rows,root,cancel)
            result=Path(output['path'])
            self.assertEqual(result.name,'original_去字幕.mp4')
            self.assertEqual(output['audio_mode'],'原音轨直接保留')
            self.assertEqual(output['regions'],[(0,12,320,40),(0,115,320,38)])
            self.assertGreater(output['changed_mask_pixels'],0)
            info=probe(result,cancel)
            video=next(s for s in info['streams'] if s['codec_type']=='video')
            self.assertEqual((video['width'],video['height']),(320,180))
            self.assertAlmostEqual(float(info['format']['duration']),16,delta=.12)
            def audio_hash(path):
                return run([executable('ffmpeg'),'-v','error','-i',str(path),'-map','0:a','-c','copy','-f','streamhash','-hash','sha256','-'],cancel).strip()
            self.assertEqual(audio_hash(source),audio_hash(result))
            self.assertEqual(file_digest(source),digest)
            for name,video_path in [('before',source),('after',result)]:
                ff(['-ss',1,'-i',video_path,'-frames:v',1,root/(name+'.png')],cancel)
            a=np.asarray(Image.open(root/'before.png'));b=np.asarray(Image.open(root/'after.png'))
            for y0,y1 in ((12,52),(115,153)):
                self.assertLess(np.count_nonzero(b[y0:y1]>235),np.count_nonzero(a[y0:y1]>235)//2)
            # Outside the selected rows, the same object remains in place.
            # RGB/YUV conversion and lossy H.264 introduce small round-trip
            # differences even outside a mask; the content must stay intact.
            self.assertLess(np.mean(np.abs(a[72:100,20:70].astype(float)-b[72:100,20:70])),5)
            self.assertFalse(any(root.glob('.去字幕_*')))

    def test_cancel_and_unique_names_and_silent_video(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=fixture(root,1,audio=False);cancel=threading.Event()
            previous=root/'original_去字幕.mp4';previous.write_bytes(b'do not overwrite')
            rows=[(0,115,320,38)]
            cancel.set()
            with self.assertRaises(Cancelled):remove_subtitles(source,rows,root,cancel)
            self.assertEqual(previous.read_bytes(),b'do not overwrite')
            self.assertFalse((root/'original_去字幕_2.mp4').exists())
            cancel.clear()
            result=remove_subtitles(source,rows,root,cancel)
            self.assertEqual(Path(result['path']).name,'original_去字幕_2.mp4')
            self.assertFalse(any(s['codec_type']=='audio' for s in probe(result['path'],cancel)['streams']))


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'Needs a real Tk display')
class SubtitleOnlyUITests(unittest.TestCase):
    def test_separate_entry_keeps_production_project_and_exports(self):
        import tkinter as tk
        import app
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);source=fixture(folder,2);data=folder/'data';data.mkdir()
            with patch.dict(os.environ,{'LOCALAPPDATA':d,'YANGNING_DATA_ROOT':str(folder/'profile'),'YANGNING_INSTALL_ROOT':''}),patch.object(app,'DATA',data),patch.object(app,'STATE',data/'queue.json'),patch('app.open_path'),patch('subtitle_remove_ui.messagebox.showwarning'):
                root=tk.Tk();studio=app.App(root);root.update()
                try:
                    studio.v['video'].set('original-production.mp4')
                    studio.sequence_panel.layout_vars['portrait']['repair_roi'].set('0,50,320,25')
                    studio.sequence_panel.layout_vars['portrait']['remove_chinese'].set(True)
                    self.assertTrue(studio.subtitle_removal_button.winfo_ismapped())
                    dialog=studio.open_subtitle_removal();root.update()
                    dialog.source.set(str(source));dialog.destination.set(str(folder))
                    picker=dialog.select_region()
                    def wait_idle():
                        end=time.monotonic()+45
                        while studio.busy and time.monotonic()<end:
                            root.update();time.sleep(.025)
                        root.update()
                        self.assertFalse(studio.busy,'Processing timed out')
                    wait_idle()
                    self.assertIsNotNone(picker.info)
                    class Event:pass
                    a=Event();a.x=picker.dw*.25;a.y=picker.dh*115/180
                    b=Event();b.x=picker.dw*.75;b.y=picker.dh*153/180
                    picker.down(a);picker.drag(b);picker.accept();root.update()
                    self.assertEqual(len(dialog.regions),1)
                    self.assertEqual((dialog.regions[0][0],dialog.regions[0][2]),(0,320))
                    dialog.preview_button.invoke();wait_idle()
                    self.assertTrue(list((folder/'去字幕预览').glob('*.mp4')))
                    dialog.export_button.invoke();wait_idle()
                    self.assertTrue(Path(dialog.last_file).is_file())
                    self.assertEqual(studio.v['video'].get(),'original-production.mp4')
                    self.assertEqual(studio.sequence_panel.layout_vars['portrait']['repair_roi'].get(),'0,50,320,25')
                    self.assertTrue(studio.sequence_panel.layout_vars['portrait']['remove_chinese'].get())
                    dialog.close()
                finally:
                    for timer in root.tk.call('after','info'):
                        try:root.after_cancel(timer)
                        except Exception:pass
                    root.destroy()


if __name__=='__main__':unittest.main()
