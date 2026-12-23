"""Independent subtitle-only export using the existing glyph repair engine."""
import json
import math
import tempfile
from pathlib import Path

from glyph_removal import process
from media import Cancelled, probe
from roi_picker import normalized_stream, stamp
from sequence_vnext import ff


def normalize_regions(regions,width,height):
    """All selected bands are full-width; merge overlapping rows, not gaps."""
    intervals=[]
    for roi in regions:
        if len(roi)!=4:
            raise ValueError('请选择有效字幕区域。')
        _,y,_,h=map(int,roi)
        if y<0 or h<2 or y+h>height:
            raise ValueError('字幕区域超出画面，请重新框选。')
        intervals.append((y,y+h))
    if not intervals:
        raise ValueError('请先框选字幕行。')
    merged=[]
    for a,b in sorted(intervals):
        if merged and a<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else:
            merged.append((a,b))
    return [(0,a,width,b-a) for a,b in merged]


def available_path(folder,stem):
    dest=folder/(stem+'.mp4')
    i=2
    while dest.exists():
        dest=folder/(f'{stem}_{i}.mp4')
        i+=1
    return dest


def remove_subtitles(source,regions,destination,cancel,*,preview=False,start=0,progress=lambda _:None,source_stamp=None):
    """Video + selected rows only. No SRT, text rewriting, audio alignment or layout."""
    if not str(source).strip() or not Path(source).is_file():
        raise ValueError('请选择原视频。')
    if not str(destination).strip():
        raise ValueError('请选择保存文件夹。')
    source=Path(source).resolve()
    initial=stamp(source)
    if source_stamp is not None and initial!=source_stamp:
        raise ValueError('原视频已更换，请重新框选字幕。')
    meta=probe(source,cancel)
    stream=normalized_stream(source,cancel)
    total=float(meta['format']['duration'])
    if not math.isfinite(total) or total<=0:
        raise ValueError('无法取得视频时长。')
    bands=normalize_regions(regions,stream['width'],stream['height'])
    at=float(start) if preview else 0.0
    if not math.isfinite(at) or not 0<=at<total:
        raise ValueError('预览起点超出视频时长。')
    duration=min(15,total-at) if preview else total
    root=Path(destination).expanduser().resolve()
    root.mkdir(parents=True,exist_ok=True)
    folder=root/'去字幕预览' if preview else root
    folder.mkdir(parents=True,exist_ok=True)
    stem=source.stem+('_去字幕_15秒预览' if preview else '_去字幕')
    audio_count=sum(s['codec_type']=='audio' for s in meta['streams'])
    audio_mode='原声'
    with tempfile.TemporaryDirectory(prefix='.去字幕_',dir=folder) as work:
        work=Path(work)
        repaired=Path(process(str(source),work/'repaired.mp4',stream,bands[0],cancel,at,duration,progress,regions=bands))
        report=json.loads(repaired.with_suffix('.glyph.json').read_text(encoding='utf8'))
        # Full exports reuse the source audio directly where MP4 supports it.
        # The repair engine's first audio track suffices for the 15-second preview.
        candidate=repaired
        if not preview and audio_count:
            candidate=work/'complete.mp4'
            base=['-i',repaired,'-i',source,'-map','0:v:0','-map','1:a','-c:v','copy']
            try:
                ff([*base,'-c:a','copy','-t',duration,'-movflags','+faststart',candidate],cancel)
                audio_mode='原音轨直接保留'
            except Cancelled:
                raise
            except RuntimeError:
                ff([*base,'-c:a','aac','-b:a','192k','-t',duration,'-movflags','+faststart',candidate],cancel)
                audio_mode='原声转为兼容AAC'
        checked=probe(candidate,cancel)
        video=next(s for s in checked['streams'] if s['codec_type']=='video')
        if (video['width'],video['height'])!=(stream['width'],stream['height']):
            raise RuntimeError('输出画幅异常，未导出。')
        if abs(float(checked['format']['duration'])-duration)>.12:
            raise RuntimeError('输出时长异常，未导出。')
        expected_audio=min(1,audio_count) if preview else audio_count
        if sum(s['codec_type']=='audio' for s in checked['streams'])!=expected_audio:
            raise RuntimeError('原声音轨不完整，未导出。')
        if stamp(source)!=initial:
            raise ValueError('处理期间原视频已改变，未导出。')
        if cancel.is_set():
            raise Cancelled('已停止')
        dest=available_path(folder,stem)
        candidate.replace(dest)
    return dict(path=str(dest),duration=duration,preview=preview,regions=bands,
                changed_mask_pixels=report['changed_mask_pixels'],audio_mode=audio_mode)
