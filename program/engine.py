import os,json,math,tempfile,threading,hashlib,sys,shutil,subprocess,bisect,re
from pathlib import Path
from fractions import Fraction
import numpy as np
from scipy.interpolate import PchipInterpolator
from PIL import Image,ImageDraw
from media import executable,run,probe,parse_srt,write_subs,Cancelled
from audio_edit import detect,propose,apply,mapped,mapped_cue_start,extend_short_sentences,import_plan,export_plan,validate_events,pause_summary
from picture_cuts import quiet_picture_cuts,picture_clock
VERSION='0.14.10'

def square_pixel_stream(stream):
    """Preserve display geometry when decoding to raw RGB, which has no SAR."""
    result=dict(stream)
    value=stream.get('sample_aspect_ratio')
    if value in (None,'N/A','0:1','1:1'):return result
    try:
        sar=Fraction(value.replace(':','/'))
        if sar<=0:raise ValueError()
    except (ValueError,ZeroDivisionError,AttributeError):
        raise ValueError('无法读取视频像素比例，请检查原视频。')
    width=max(2,2*round(Fraction(stream['width'])*sar/2))
    result.update(width=width,sample_aspect_ratio='1:1',
                  original_width=stream['width'],original_sample_aspect_ratio=value)
    return result

def playback_speed(job):
    try:speed=float(job.get('speed', 1.0))
    except (TypeError,ValueError):raise ValueError('请选择有效的成片倍速。')
    if not math.isfinite(speed) or not 0.5<=speed<=2.0:raise ValueError('成片倍速须在0.5–2.0之间。')
    return speed

def visual_timeline(source,target,source_duration,target_duration):
    """v0.12.5 picture mapping: anchor sentence starts and both video endpoints."""
    if [c[0] for c in source]!=[c[0] for c in target]:
        raise ValueError('画面与配音字幕编号不对应。')
    tx=[0.]+[float(c[1]) for c in target[1:]]+[float(target_duration)]
    sx=[0.]+[float(c[1]) for c in source[1:]]+[float(source_duration)]
    if any(not math.isfinite(v) for v in tx+sx):
        raise ValueError('字幕时间轴存在无效数值')
    if any(b<=a for a,b in zip(tx,tx[1:])) or any(b<=a for a,b in zip(sx,sx[1:])):
        raise ValueError('逐句对应关系无法形成递增时间轴')
    return PchipInterpolator(tx,sx),tx

def selected_visual_timeline(source,target,source_duration,target_duration,job):
    cuts=job.get('_picture_cuts') or []
    if cuts:
        virtual_source,virtual_duration,restore,virtual=picture_clock(source,cuts,source_duration)
        without=dict(job,_picture_cuts=[])
        inner,anchors=selected_visual_timeline(virtual_source,target,virtual_duration,target_duration,without)
        if without.get('_picture_rescue'):job['_picture_rescue']=without['_picture_rescue']
        class CutPictureTimeline:
            def __call__(self,t):
                values=np.asarray(inner(t))
                if values.ndim:return np.asarray([restore(float(v)) for v in values.flat]).reshape(values.shape)
                return restore(float(values))
            def derivative(self):return inner.derivative()
        result=CutPictureTimeline()
        result.cut_events=[]
        for cut in cuts:
            threshold=virtual(cut['start']);lo,hi=0.,target_duration
            for _ in range(40):
                mid=(lo+hi)/2
                if float(inner(mid))<threshold:lo=mid
                else:hi=mid
            result.cut_events.append({'cue':cut['cue'],'output_time':round(hi,3),
                'source_from':cut['start'],'source_to':cut['end'],
                'skipped_source_seconds':round(cut['end']-cut['start'],3)})
        return result,anchors
    base,anchors=visual_timeline(source,target,source_duration,target_duration)
    if job.get('picture_fit')!='adaptive':return base,anchors
    # Short voice intervals now include their added sentence-end pause. Play
    # those original picture frames at 1x; the other intervals retain v0.12.5.
    class NaturalPictureTimeline:
        def __init__(self):
            self.derivative_base=base.derivative()
            self.intervals=[]
            for i in range(len(anchors)-1):
                a,b=anchors[i:i+2];start,end=float(base(a)),float(base(b))
                self.intervals.append((a,b,start,abs((end-start)-(b-a))<=.025))
        def __call__(self,time):
            def at(t):
                row=self.intervals[min(len(self.intervals)-1,max(0,bisect.bisect_right(anchors,t)-1))]
                return row[2]+(t-row[0]) if row[3] else float(base(t))
            if np.ndim(time):return np.asarray([at(float(t)) for t in np.asarray(time).flat]).reshape(np.shape(time))
            return at(float(time))
        def derivative(self):
            def rate(time):
                def at(t):
                    row=self.intervals[min(len(self.intervals)-1,max(0,bisect.bisect_right(anchors,t)-1))]
                    return 1. if row[3] else float(self.derivative_base(t))
                if np.ndim(time):return np.asarray([at(float(t)) for t in np.asarray(time).flat]).reshape(np.shape(time))
                return at(float(time))
            return rate
    natural=NaturalPictureTimeline()
    from picture_rescue import rescue
    resolved,resolved_anchors,audit=rescue(source,target,source_duration,target_duration,natural,
                                          max_level=job.get('_rescue_max_level',6))
    if audit['level']>1:
        job['_picture_rescue']=audit
    return resolved,resolved_anchors

def picture_motion_warnings(mapping,source,target,source_duration,target_duration):
    """List risky output intervals without changing the legacy start mapping."""
    warnings=[]
    for index,(src,dst) in enumerate(zip(source,target)):
        if index+1<len(source):
            left,right=dst[1],target[index+1][1]
        else:left,right=dst[1],target_duration
        if right<=left:continue
        # PCHIP can be faster than the average between anchors. Sample the
        # actual playback derivative as well as the sentence's mean speed.
        points=np.linspace(left,right,max(3,math.ceil((right-left)*10)+1))
        rates=mapping.derivative()(points)
        low,high=float(np.min(rates)),float(np.max(rates))
        if low<0.5 or high>2.0:
            warnings.append({'cue':src[0], 'output_start':round(left,3),
                             'output_end':round(right,3), 'source_start':round(float(mapping(left)),3),
                             'source_end':round(float(mapping(right)),3),
                             'min_picture_speed':round(low,3),'max_picture_speed':round(high,3),
                             'reason':'画面可能明显变慢或加速；请核对该句的定位与原字幕'})
    for cut in getattr(mapping,'cut_events',[]):
        warnings.append({'cue':cut['cue'],'output_start':cut['output_time'],
                         'output_end':cut['output_time'],'source_start':cut['source_from'],
                         'source_end':cut['source_to'],'min_picture_speed':0.,
                         'max_picture_speed':0.,'cut_source_seconds':cut['skipped_source_seconds'],
                         'reason':'按句截短画面，此处跳过原画面；请检查人物动作是否自然'})
    return warnings

def subtitle_gap_sound(raw,rate,channels,cues,duration,speed=1.):
    """Flag sustained audio energy outside SRT cues for listening review.

    Energy alone cannot prove speech; never rewrite voice or subtitles from it.
    """
    samples=np.memmap(raw,dtype=np.float32,mode='r')
    count=len(samples)//channels
    audio=samples[:count*channels].reshape(-1,channels)
    spans=[(0.,cues[0][1])]+[(left[2],right[1]) for left,right in zip(cues,cues[1:])]+[(cues[-1][2],duration)]
    result=[]
    for start,end in spans:
        if end-start<.35:continue
        loud=0.;peak=0.
        for t in np.arange(start,end-.05,.1):
            a=max(0,int(t*speed*rate));b=min(count,int(min(t+.1,end)*speed*rate))
            if b<=a:continue
            chunk=audio[a:b]
            rms=float(np.sqrt(np.mean(np.square(chunk,dtype=np.float64))))
            if rms>.05:loud+=min(.1,end-t);peak=max(peak,rms)
        if loud>=.4:
            result.append({'output_start':round(float(start),3),'output_end':round(float(end),3),
                           'audible_seconds':round(float(loud),2),'peak_rms':round(float(peak),3),
                           'reason':'字幕空白处有明显音轨声音；请试听确认是否遗漏讲话，不能仅凭响度认定为语音'})
    return result

def decoded_picture_duration(job,fps,declared,cancel):
    """Use the same actual source-picture endpoint in preview and export."""
    count_log=run([executable('ffmpeg'),'-v','error','-xerror','-i',job['video'],
                   '-an','-vf',f'fps={fps}','-f','null','-','-progress','pipe:1'],cancel)
    counts=re.findall(r'^frame=(\d+)\s*$',count_log,re.M)
    if not counts or int(counts[-1])<1:raise RuntimeError('无法确认原视频实际可解码帧数。')
    frames=int(counts[-1]);actual=frames/float(fps)
    if abs(actual-declared)>max(.5,3/float(fps)):
        raise RuntimeError('视频声明时长与实际画面相差过大，请先检查原片。')
    return frames,actual

def fingerprint(job):
    result={}
    for k in ('video','audio','source_srt','target_srt','chinese_srt','audio_reference_srt','alignment_reference_srt'):
        if k=='chinese_srt' and not (job.get('language')=='yue' and job.get('alignment')=='multi' and job.get('cantonese_alignment')=='chinese'):continue
        if not job.get(k):continue
        p=Path(job[k]).resolve();st=p.stat()
        with p.open('rb') as f:
            b=f.read(65536)
            if st.st_size>65536:f.seek(-65536,2);b+=f.read()
        result[k]={'path':str(p),'size':st.st_size,'mtime_ns':st.st_mtime_ns,'edge_sha256':hashlib.sha256(b).hexdigest()}
    return result

def save_json(path,data):
    temp=Path(str(path)+'.writing');temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8');temp.replace(path)

def prepare(job,cancel,progress=lambda s:None):
    from workflow import normalize
    job=normalize(job);job['erase_method']='off';job['shots']='';job.pop('_cleanup_profile',None)
    progress('检查字幕、视频与配音；原SRT提供画面时间，配音将重新定位')
    src=parse_srt(job['source_srt']);dst=parse_srt(job['target_srt'])
    if [c[0] for c in src]!=[c[0] for c in dst]:raise ValueError('原视频SRT与配音SRT须逐句对应，编号与数量相同。成品可按句重新分行；不同分句版本请先整理对应关系。')
    vi=probe(job['video'],cancel);v=next(s for s in vi['streams'] if s['codec_type']=='video')
    if int(v['width'])%2 or int(v['height'])%2:raise ValueError('H.264导出须偶数宽高；请先规范化奇数尺寸素材。')
    if any(int(s.get('rotation',0))%360 for s in v.get('side_data_list',[])) or int(v.get('tags',{}).get('rotate',0))%360:raise ValueError('视频有旋转标记，请先按正确方向导出后导入。')
    if v.get('color_transfer') in ('smpte2084','arib-std-b67'):raise ValueError('此版处理SDR素材；检测到HDR，不能无提示改变色彩，请先正规转换为SDR。')
    v=square_pixel_stream(v)
    if v.get('original_sample_aspect_ratio'):
        progress(f"自动校正像素比例：{v['original_width']}×{v['height']} → {v['width']}×{v['height']}，保持原显示比例")
    fps=Fraction(v.get('avg_frame_rate','0/1'));vd=float(v.get('duration',vi['format']['duration']))
    if fps<=0:raise ValueError('无法读取有效的原视频帧率。')
    if src[-1][2]>vd+.2:raise ValueError(f'原视频SRT末尾为{src[-1][2]:.2f}秒，超出原视频{vd:.2f}秒。第三行时间应对应原画面，不要求对应新配音。')
    ai=probe(job['audio'],cancel);a=next(s for s in ai['streams'] if s['codec_type']=='audio');rate=int(a.get('sample_rate',48000));channels=min(2,int(a.get('channels',2)))
    output=Path(job['output']).resolve();output.mkdir(parents=True,exist_ok=True);folder=Path(tempfile.mkdtemp(prefix='YangNing_',dir=output))
    audio=job['audio']
    raw=folder/'original.f32';progress('提取原配音，保留声道/采样率，不调速、不统一改音量')
    args=[executable('ffmpeg'),'-v','error','-y','-i',str(audio),'-vn','-ac',str(channels),'-ar',str(rate)]
    run(args+['-f','f32le',str(raw)],cancel);duration=raw.stat().st_size/(4*channels*rate)
    if job.get('audio_reference_srt'):
        from sound_report import load_reference
        load_reference(job['audio_reference_srt'],duration)
    if job.get('alignment')=='multi':
        from multilingual import align
        if job['language']=='yue' and job.get('cantonese_alignment','chinese')=='chinese':
            from cantonese_reference import remap
            chinese=parse_srt(job['chinese_srt'])
            if chinese[-1][2]>vd+.2:raise ValueError('中文辅助 SRT 超出原视频时长。')
            progress('使用中文 SRT 辅助定位粤语配音；粤语 SRT 用于字幕输出')
            aligned_chinese=align(chinese,audio,folder,cancel,progress,'yue',duration)
            dst=remap(chinese,aligned_chinese,dst,folder)
        else:
            original_subtitles=dst
            reference=(parse_srt(job['alignment_reference_srt'])
                       if job.get('alignment_reference_srt') else dst)
            from multilingual import keep_display_subtitles
            if [c[0] for c in reference]!=[c[0] for c in original_subtitles]:
                raise ValueError('配音定位参考稿与正式 SRT 的句号及数量不一致。')
            located=align(reference,audio,folder,cancel,progress,job['language'],duration)
            # ASR/reference wording is used solely to find voice timestamps.
            # The displayed subtitle must retain the user's original SRT text.
            dst=keep_display_subtitles(original_subtitles,located)
    elif dst[-1][2]>duration+.15:raise ValueError('已校对配音SRT超出音频；若只有原视频时间，请选择自动定位。')
    if dst[-1][2]>duration+.1:raise ValueError('定位超出音频时长，停止导出以防截断。')
    silences=detect(raw,rate,channels,cancel);word_rows=json.loads((folder/'words.json').read_text(encoding='utf8'))['words'] if (folder/'words.json').is_file() else None
    events=propose(dst,silences,duration,rate,channels,raw,job.get('trim',True),word_rows,job.get('language'))
    if job.get('picture_fit')=='adaptive' and not job.get('_pause_override'):
        needed={}
        for index,(s,d) in enumerate(zip(src,dst)):
            se=src[index+1][1] if index+1<len(src) else vd
            de=dst[index+1][1] if index+1<len(dst) else duration
            needed[s[0]]=max(0.,se-s[1]-(mapped(de,events)-mapped(d[1],events))/playback_speed(job))
        # Try the unchanged picture and adjacent/local borrowing before any
        # destructive picture cut. Only an unresolved local plan may cut.
        estimated_total=mapped(duration,events)/playback_speed(job)
        estimated=[(i,mapped_cue_start(a,events)/playback_speed(job),
                    mapped(b,events)/playback_speed(job),text) for i,a,b,text in dst]
        trial=dict(job,_picture_cuts=[],_rescue_max_level=4)
        selected_visual_timeline(src,estimated,vd,estimated_total,trial)
        needs_cut=trial.get('_picture_rescue',{}).get('status')=='picture_cut_needed'
        cuts=(quiet_picture_cuts(job['video'],src,vd,
               any(s['codec_type']=='audio' for s in vi['streams']),cancel,needed)
              if needs_cut else [])
        job['_picture_cuts']=cuts
        save_json(folder/'原画面静音剪切记录.json',cuts)
        if cuts:progress(f'原片句间确认{len(cuts)}处静音且画面变化较小的候选剪切；请预览每处人物动作')
        # Never lengthen narration merely to satisfy sentence picture anchors.
        # The picture rescue runs first; optional pause insertion requires an
        # explicit project setting and a separate listening review.
        additions=[]
        if job.get('allow_pause_additions') is True:
            events,additions=extend_short_sentences(src,dst,events,vd,duration,playback_speed(job),cuts)
        save_json(folder/'句尾补停顿记录.json',additions)
        for item in additions:
            progress(f"{item['reason']} {item['seconds']:.2f}秒；请试听语气是否自然")
    export_plan(events,folder/'pause_plan.csv')
    if job.get('_pause_override'):export_plan(job['_pause_override'],folder/'pause_plan.csv')
    settings=dict(job);settings.pop('_pause_override',None);settings.pop('_test_model',None)
    save_json(folder/'analysis.json',{'version':VERSION,'publish_settings':job.get('publish_settings') or None,'job':settings,'fingerprint':fingerprint(job),'source':src,'target':dst,'rate':rate,'channels':channels,'audio_duration':duration,'video_duration':vd,'video_stream':v,'fps':str(fps),'silences':silences,'review_note':'停顿为建议值，可试听修改。定位由参考稿约束，不是独立转写或语义正确性认证。'})
    total,active=preview_audio(folder,cancel);progress(pause_summary(duration,total,active,playback_speed(job)))
    speed=playback_speed(job)
    adjusted=[(i,mapped_cue_start(a,active)/speed,mapped(b,active)/speed,txt) for i,a,b,txt in dst]
    picture,_=selected_visual_timeline(src,adjusted,vd,total,job)
    preliminary=picture_motion_warnings(picture,src,adjusted,vd,total)
    if preliminary:
        save_json(folder/'画面时间轴警告.json',preliminary)
        progress(f'画面时间轴发现{len(preliminary)}处速度或剪切提醒；请查看画面时间轴警告.json并检查人物动作。')
        too_fast=[w for w in preliminary if w['max_picture_speed']>1.5]
        if job.get('picture_fit')=='adaptive' and too_fast:
            progress('无法自然匹配的句号：'+','.join(str(w['cue']) for w in too_fast)+'；将阻止快进画面导出，请核对原片与配音定位。')
    gaps=subtitle_gap_sound(folder/'edited.f32',rate,channels,adjusted,total,speed)
    save_json(folder/'字幕覆盖警告.json',gaps)
    for gap in gaps:
        progress(f"字幕覆盖提示：成片{gap['output_start']:.2f}–{gap['output_end']:.2f}秒字幕空白，但音轨有明显声音；请试听确认")
    if job.get('trim',True) and not active:progress('提示：未剪除空白。未检测到符合安全条件的长静音；静音阈值或配音底噪可能影响检测，请试听核查。')
    progress('分析完成，可编辑停顿表并进行原声/优化A-B试听：'+str(folder))
    return str(folder)

def preview_audio(folder,cancel):
    folder=Path(folder);m=json.loads((folder/'analysis.json').read_text(encoding='utf8'))
    if m.get('version') not in ('0.10.0','0.10.1',VERSION):raise ValueError('旧工程含旧版声音处理，请从原素材重新分析。')
    ev=validate_events(import_plan(folder/'pause_plan.csv'),m['audio_duration']);r,c=m['rate'],m['channels']
    speed=playback_speed(m['job'])
    plan_hash=hashlib.sha256((folder/'pause_plan.csv').read_bytes()+json.dumps([VERSION,speed,m['job'].get('denoise'),m['job'].get('clean_mode','standard'),m['job'].get('mute',True),m['job'].get('audio_profile'),m['job'].get('audio_separate')],sort_keys=True).encode('utf8')).hexdigest()
    cache_path=folder/'audio_versions.json'
    if cache_path.is_file():
        cache=json.loads(cache_path.read_text(encoding='utf8'))
        if cache.get('plan_hash')==plan_hash and all((folder/cache[k]).is_file() for k in ('A','B')) and (folder/'edited.f32').is_file() and (folder/'声音处理明细.txt').is_file():return cache['duration'],ev
    audio_source=folder/'original.f32'
    from voice_clean import enabled,process_wav
    if enabled(m['job']):
        audio_source=folder/'enhanced.f32'
        if not audio_source.exists():
            run([executable('ffmpeg'),'-v','error','-y','-f','f32le','-ar',str(r),'-ac',str(c),'-i',str(folder/'original.f32'),'-c:a','pcm_f32le',str(folder/'original.wav')],cancel)
            process_wav(folder/'original.wav',folder/'enhanced.wav',m['job'],cancel)
            run([executable('ffmpeg'),'-v','error','-y','-i',str(folder/'enhanced.wav'),'-f','f32le',str(audio_source)],cancel)
    total=apply(audio_source,folder/'edited.f32',r,c,ev,cancel)
    original=folder/'A_original.m4a'
    if not original.exists():run([executable('ffmpeg'),'-v','error','-y','-i',m['job']['audio'],'-map','0:a:0','-c:a','aac','-b:a','192k',str(original)],cancel)
    import uuid
    optimized=folder/('B_optimized_'+uuid.uuid4().hex[:10]+'.m4a')
    args=[executable('ffmpeg'),'-v','error','-y','-f','f32le','-ar',str(r),'-ac',str(c),'-i',str(folder/'edited.f32')]
    if speed!=1.0:args+=['-af',f'atempo={speed}']
    run(args+['-c:a','aac','-b:a','192k',str(optimized)],cancel)
    total/=speed
    adjusted=[(i,mapped_cue_start(a,ev)/speed,mapped(b,ev)/speed,text) for i,a,b,text in m['target']]
    if 'video_stream' in m:
        write_subs(adjusted,folder,m['video_stream']['width'],m['video_stream']['height'],m['job'].get('font') or 'Noto Serif CJK JP',round(m['video_stream']['height']*float(m['job'].get('font_percent',5.6))/100))
    from sound_report import write_report
    sound_meta=json.loads((folder/'声音处理报告.json').read_text(encoding='utf8')) if enabled(m['job']) else {'enabled':False,'mode':'original_audio'}
    if m['job'].get('audio_reference_srt') and not sound_meta.get('reference_path'):
        from sound_report import load_reference
        sound_meta.update(load_reference(m['job']['audio_reference_srt'],m['audio_duration']))
    write_report(folder,sound_meta,m['audio_duration'],events=ev,speed=speed,source=m['job']['audio'],timeline='原配音时间轴',output_duration=total,cues=sound_meta.get('reference_cues',m['target']),subtitle_reference=sound_meta.get('reference_path') or m['job'].get('target_srt',''))
    save_json(cache_path,{'A':original.name,'B':optimized.name,'plan_hash':plan_hash,'duration':total})
    return total,ev

def render_preview(folder,time,cancel):
    folder=Path(folder);m=json.loads((folder/'analysis.json').read_text(encoding='utf8'))
    total,events=preview_audio(folder,cancel);speed=playback_speed(m['job']);t=float(time)
    if not 0<=t<total:raise ValueError('预览时间超出视频。')
    cues=[(i,mapped_cue_start(a,events)/speed,mapped(b,events)/speed,text) for i,a,b,text in m['target']]
    _,actual=decoded_picture_duration(m['job'],Fraction(m['fps']),m['video_duration'],cancel)
    inv,_=selected_visual_timeline(m['source'],cues,actual,total,m['job'])
    st=float(inv(t))
    image=folder/'source_preview.png';Image.fromarray(frame_at(m['job']['video'],st,cancel,m['video_stream'])).save(image)
    if not m.get('publish_settings'):return str(image)
    from publish import make_ass,canvas_style
    from publish_style import normalize_style
    opts={**m['publish_settings'],**normalize_style(m['publish_settings'])}
    opts,cw,ch=canvas_style(opts,m['video_stream'])
    vw,vh,vx,vy=make_ass(folder/'publish.ass',cues,opts,m['video_stream'],total,cw,ch)
    if not (folder/'fonts').exists():shutil.copytree(Path(__file__).parent/'fonts',folder/'fonts')
    graph=f'[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[bg];[1:v]scale={vw}:{vh},setsar=1[teacher];[bg][teacher]overlay={vx}:{vy},setpts=PTS+{t}/TB,ass=publish.ass:fontsdir=fonts[v]'
    path=folder/'preview.png'
    if opts['background']:
        run([executable('ffmpeg'),'-v','error','-y','-filter_complex_threads','1','-i',str(Path(opts['background']).resolve()),'-i',str(image),'-filter_complex',graph,'-map','[v]','-frames:v','1',str(path)],cancel,cwd=folder)
    else:
        run([executable('ffmpeg'),'-v','error','-y','-i',str(image),'-vf',f'setpts=PTS+{t}/TB,ass=publish.ass:fontsdir=fonts','-frames:v','1',str(path)],cancel,cwd=folder)
    return str(path)

def frame_at(video,time,cancel,stream=None):
    p=Path(tempfile.mkdtemp(prefix='yn-frame-'))/'frame.png'
    try:
        filters=['-vf',f"scale={stream['width']}:{stream['height']}:flags=lanczos,setsar=1"] if stream and stream.get('original_sample_aspect_ratio') else []
        run([executable('ffmpeg'),'-v','error','-y','-ss',str(max(0,time)),'-i',video]+filters+['-frames:v','1',str(p)],cancel)
        return np.asarray(Image.open(p).convert('RGB')).copy()
    finally:shutil.rmtree(p.parent,ignore_errors=True)


def render(folder,cancel,progress=lambda s:None):
    folder=Path(folder);m=json.loads((folder/'analysis.json').read_text(encoding='utf8'));job=m['job']
    if fingerprint(job)!=m['fingerprint']:raise ValueError('素材在分析后发生变化，请重新分析，避免用旧时间轴导出。')
    total,events=preview_audio(folder,cancel)
    progress(pause_summary(m['audio_duration'],total,events,playback_speed(job)))
    src=m['source'];dst=m['target'];v=m['video_stream'];w,h=v['width'],v['height'];fps=Fraction(m['fps']);f=float(fps);vd=m['video_duration']
    speed=playback_speed(job)
    adjusted=[(i,mapped_cue_start(a,events)/speed,mapped(b,events)/speed,txt) for i,a,b,txt in dst]
    if any(b<=a or a<0 or b>total+.15 for i,a,b,txt in adjusted):raise ValueError('停顿调整后字幕无效，未导出')
    caption_gaps=subtitle_gap_sound(folder/'edited.f32',m['rate'],m['channels'],adjusted,total,speed)
    save_json(folder/'字幕覆盖警告.json',caption_gaps)
    font=job.get('font') or ('Noto Serif CJK JP' if job.get('language')=='ja' else 'Arial')
    if ',' in font or '\n' in font:raise ValueError('字体名不能包含逗号或换行')
    size=float(job.get('font_percent',5.6))
    if not 1<=size<=15:raise ValueError('字号须为高度的1–15%')
    write_subs(adjusted,folder,w,h,font,round(h*size/100))
    # Some phone/remuxed clips overstate their last displayed frame by a few
    # ticks. Count the actual CFR decoder output before building the inverse map;
    # do not request non-existent tail frames or hide a broken decode with black.
    progress('核对实际可解码画面，避免手机剪辑的尾部时间戳误差')
    decoded_frames,decoded_vd=decoded_picture_duration(job,fps,vd,cancel)
    if src[-1][2]>decoded_vd+.15:raise ValueError('原字幕超出实际可解码画面，请检查字幕末尾。')
    inv,tx=selected_visual_timeline(src,adjusted,decoded_vd,total,job);n=math.ceil(total*f)
    motion_warnings=picture_motion_warnings(inv,src,adjusted,decoded_vd,total)
    save_json(folder/'画面补救记录.json',job.get('_picture_rescue',{'level':1,'status':'normal','review_required':False}))
    save_json(folder/'画面时间轴警告.json',motion_warnings)
    severe=[row for row in motion_warnings if row['max_picture_speed']>(1.5 if job.get('picture_fit')=='adaptive' else 4.0)]
    if severe:
        row=severe[0]
        raise ValueError(f"第{row['cue']}句成片{row['output_start']:.2f}–{row['output_end']:.2f}秒需要原画面最高{row['max_picture_speed']:.1f}倍速；已限制句尾停顿并只剪原声静音的句间画面，仍无法自然匹配。请检查该句原片和配音定位，或手工选择安全画面；详情见画面时间轴警告.json。未导出快进视频。")
    if job.get('_picture_rescue',{}).get('review_required'):
        progress('画面采用全局兜底；请复核画面补救记录.json中的逐句对应和人物动作')
    for warning in motion_warnings:
        if warning.get('cut_source_seconds'):
            progress(f"画面剪切提示：接第{warning['cue']}句，成片{warning['output_start']:.2f}秒跳过原片{warning['cut_source_seconds']:.2f}秒；请预览人物动作")
        else:
            progress(f"画面速度提示：第{warning['cue']}句，成片{warning['output_start']:.2f}–{warning['output_end']:.2f}秒，原片{warning['source_start']:.2f}–{warning['source_end']:.2f}秒；请核对定位")
    # Keep the source bitrate rather than a fixed 480x854 preset. CRF fallback is explicit.
    bitrate=int(v.get('bit_rate') or max(500000,int(m.get('video_bitrate',0))))
    bitrate_known=bool(v.get('bit_rate'))
    vf=[];video_map='0:v:0';ow,oh=w,h
    if m.get('publish_settings'):
        from publish import make_ass,canvas_style
        from publish_style import normalize_style
        opts={**m['publish_settings'],**normalize_style(m['publish_settings'])}
        opts,cw,ch=canvas_style(opts,v)
        vw,vh,vx,vy=make_ass(folder/'publish.ass',adjusted if job.get('burn',False) else [],opts,v,total,cw,ch)
        fonts=Path(__file__).parent/'fonts'
        if not (folder/'fonts').exists():shutil.copytree(fonts,folder/'fonts')
        overlay_filter=',ass=publish.ass:fontsdir=fonts' if job.get('burn',False) or opts.get('title','').strip() else ''
        graph=f'[2:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[bg];[0:v]scale={vw}:{vh},setsar=1[teacher];[bg][teacher]overlay={vx}:{vy}:shortest=1{overlay_filter}[v]'
        vf=['-loop','1','-i',str(Path(opts['background']).resolve()),'-filter_complex_threads','1','-filter_complex',graph];video_map='[v]';ow,oh=1080,1920
        if not opts['background']:
            vf=['-vf','ass=publish.ass:fontsdir=fonts'] if job.get('burn',False) or opts.get('title','').strip() else [];video_map='0:v:0';ow,oh=w,h
    elif job.get('burn',False):vf=['-vf','ass=subtitles.ass']
    partial=folder/'video.partial.mp4';final=folder/'video.mp4'
    decode_filter=f'fps={fps}'
    if v.get('original_sample_aspect_ratio'):decode_filter+=f',scale={w}:{h}:flags=lanczos,setsar=1'
    decargs=[executable('ffmpeg'),'-v','error','-threads','2','-i',job['video'],'-an','-vf',decode_filter,'-f','rawvideo','-pix_fmt','rgb24','pipe:1']
    encargs=[executable('ffmpeg'),'-v','error','-y','-f','rawvideo','-pix_fmt','rgb24','-s',f'{w}x{h}','-r',str(fps),'-i','pipe:0','-i',json.loads((folder/'audio_versions.json').read_text(encoding='utf8'))['B']]+vf+['-map',video_map,'-map','1:a:0','-c:v','libx264','-threads','4','-preset','slow']
    encargs+=['-crf','16'] if m.get('publish_settings') else (['-b:v',str(bitrate),'-maxrate',str(round(bitrate*1.5)),'-bufsize',str(bitrate*2)] if bitrate_known else ['-crf','14'])
    encargs+=['-r',str(fps),'-pix_fmt','yuv420p','-c:a','copy','-t',str(total),'-movflags','+faststart','video.partial.mp4']
    if v.get('color_primaries')=='bt709':encargs[-1:-1]=['-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709']
    flags=0x08000000 if os.name=='nt' else 0;checks=[];repeats=0;max_repeats=0;last_wanted=-1;frame=None;current=-1
    progress(f'按显示尺寸 {w}×{h} / {fps}fps 编码；原视频码率 '+(str(bitrate//1000)+'kbps' if bitrate_known else '未知，使用CRF14'))
    # Isolated per-job output, no re-use of an open output pathname across jobs.
    with (folder/'decoder.log').open('wb') as dl,(folder/'encoder.log').open('wb') as el:
        dec=subprocess.Popen(decargs,stdout=subprocess.PIPE,stderr=dl,creationflags=flags);enc=subprocess.Popen(encargs,stdin=subprocess.PIPE,stderr=el,cwd=folder,creationflags=flags)
        try:
            sample_ids=set(int(t*f) for t in tx if t<total)
            for k in range(n):
                if cancel.is_set():raise Cancelled()
                st=float(inv(min(total,k/f)));wanted=min(round(st*f),decoded_frames-1)
                while current<wanted:
                    buf=bytearray();need=w*h*3
                    while len(buf)<need:
                        chunk=dec.stdout.read(need-len(buf))
                        if not chunk:break
                        buf.extend(chunk)
                    if len(buf)!=need:raise RuntimeError('原视频解码提前结束；未补黑帧或静帧。')
                    frame=buf;current+=1
                if frame is None:raise RuntimeError('缺少视频首帧')
                repeats=repeats+1 if wanted==last_wanted else 1;max_repeats=max(max_repeats,repeats);last_wanted=wanted
                fr=np.frombuffer(frame,np.uint8).reshape(h,w,3)
                if k in sample_ids:
                    p=folder/f'check_{k:06}.jpg';Image.fromarray(fr).save(p,quality=90);checks.append(p.name)
                enc.stdin.write(fr.tobytes())
                if k%max(1,round(f*3))==0:progress(f'视频编码 {100*k/n:.0f}%')
            enc.stdin.close()
            import time
            while enc.poll() is None:
                if cancel.is_set():raise Cancelled()
                time.sleep(.1)
            if enc.returncode:raise RuntimeError('编码失败，请查看 encoder.log；未标记为完成。')
        finally:
            for p in (dec,enc):
                if p.poll() is None:p.kill()
                p.wait()
            if dec.stdout:dec.stdout.close()
            if enc.stdin and not enc.stdin.closed:enc.stdin.close()
    progress('完整解码检查、音轨检查及字幕越界检查')
    # ffmpeg may exit 0 despite recoverable corrupt packets: fail on any error output as well.
    validation=run([executable('ffmpeg'),'-v','error','-xerror','-i',str(partial),'-f','null','-'],cancel)
    if validation.strip():raise RuntimeError('完整性检查返回错误：'+validation[-1000:])
    pi=probe(partial,cancel);pv=next(s for s in pi['streams'] if s['codec_type']=='video');pa=next(s for s in pi['streams'] if s['codec_type']=='audio')
    if [pv['width'],pv['height']]!=[ow,oh] or abs(float(Fraction(pv['avg_frame_rate'])-fps))*total>.01:raise RuntimeError('导出分辨率/帧率与目标不一致')
    if pv.get('sample_aspect_ratio') not in (None,'N/A','0:1','1:1'):raise RuntimeError('导出像素比例校验失败')
    if abs(float(pv['duration'])-float(pa['duration']))>max(.10,2/f):raise RuntimeError('音视频结尾时长偏差超限')
    if adjusted[-1][2]>float(pi['format']['duration'])+.05:raise RuntimeError('末条字幕超出导出时长')
    partial.replace(final)
    if m.get('publish_settings'):
        from publish import write_cover,COVER_DEFAULTS
        write_cover({**COVER_DEFAULTS,**opts},folder,cancel,final)
    shutil.copyfile(folder/json.loads((folder/'audio_versions.json').read_text(encoding='utf8'))['B'],folder/'voice.m4a')
    durations={'original_video_seconds':vd,'original_audio_seconds':m['audio_duration'],'output_seconds':float(pi['format']['duration']),'pause_reductions':sum(e['kind']=='cut' and '结尾' not in e['reason'] for e in events),'pause_additions':sum(e['kind']=='add' for e in events),'removed_seconds':sum(e['end']-e['start'] for e in events if e['kind']=='cut'),'added_seconds':sum(e['seconds'] for e in events if e['kind']=='add')}
    rescue_audit=job.get('_picture_rescue',{'level':1,'status':'normal','review_required':False})
    alignment_audit=json.loads((folder/'alignment_diagnostics.json').read_text(encoding='utf8')).get('rescue') if (folder/'alignment_diagnostics.json').is_file() else None
    report={'version':VERSION,**durations,'decoded_source_frames':decoded_frames,'decoded_source_seconds':decoded_vd,'resolution':[ow,oh],'fps':str(fps),'video_bitrate':pv.get('bit_rate'),'audio_bitrate':pa.get('bit_rate'),'audio_target_bitrate':192000,'full_decode_passed':True,'timeline_checked':True,'cue_count':len(adjusted),'reference_guided_alignment':job.get('alignment') in ('english','multi'),'visual_review_required':bool(motion_warnings or caption_gaps or rescue_audit.get('review_required') or (alignment_audit or {}).get('review_required')),'alignment_rescue':alignment_audit,'picture_fit':job.get('picture_fit','smooth'),'picture_cuts':job.get('_picture_cuts',[]),'picture_rescue':rescue_audit,'subtitle_removal':False,'max_identical_source_frames':max_repeats,'sample_frames':checks,'picture_motion_warnings':motion_warnings,'subtitle_gap_sound_warnings':caption_gaps,'warnings':['自动检查不认证译稿与听感，请试听并抽查音画同步。','时间轴同步不等于口型合成。']+([f'配音第{alignment_audit["cue"]}句用原音频局部重新定位，请人工试听并复核字幕。'] if (alignment_audit or {}).get('review_required') else [])+([f'画面补救第{rescue_audit["level"]}级改变了逐句画面对应，请复核合并区间。'] if rescue_audit.get('review_required') else [])+([f'发现{len(motion_warnings)}处画面速度或剪切异常，请查看画面时间轴警告.json并核对人物动作。'] if motion_warnings else [])+([f'发现{len(caption_gaps)}处无字幕但音轨有明显声音，请查看字幕覆盖警告.json并试听确认。'] if caption_gaps else []),'speech_speed':speed,'pause_adjusted_audio_seconds':total*speed,'pitch_preserved':True}
    save_json(folder/'report.json',report)
    (folder/'停顿压缩结果.txt').write_text(pause_summary(m['audio_duration'],total,events,playback_speed(job))+f'\n输出倍速{speed:g}倍，保持音调；请试听并检查同步。\n',encoding='utf-8-sig')
    progress('完成并通过解码检查：'+str(final)+'；'+pause_summary(m['audio_duration'],total,events,playback_speed(job)));return str(folder)

def process(job,cancel,progress=lambda s:None):
    folder=job.get('analysis') or prepare(job,cancel,progress)
    return render(folder,cancel,progress)

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('job');p.add_argument('--analyze',action='store_true');a=p.parse_args();j=json.loads(Path(a.job).read_text(encoding='utf-8-sig'))
    print(prepare(j,threading.Event(),print) if a.analyze else process(j,threading.Event(),print))
