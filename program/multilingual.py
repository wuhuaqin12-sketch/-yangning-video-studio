"""Local reference-guided multilingual alignment; never uses source timestamps as narration times."""
import json,math,os,re,subprocess,sys,time,unicodedata
from pathlib import Path
from media import Cancelled,executable,run
LANGUAGES={'en','ja','fr','de','es','it','ko','pt','zh','id','yue'}
def keep_display_subtitles(display, located):
    """Use only verified voice times from a separate positioning reference."""
    if [c[0] for c in display]!=[c[0] for c in located]:
        raise ValueError('配音定位参考稿与正式 SRT 的句号及数量不一致。')
    return [(original[0],cue[1],cue[2],original[3])
            for original,cue in zip(display,located)]

def text_key(text):
    text=re.sub('<[^>]*>','',text)
    return ''.join(c for c in unicodedata.normalize('NFKC',text).casefold() if c.isalnum())
def validate(cues,result,duration,join_subwords=False):
    segments=result.get('segments',[])
    # Some languages are split into different segment counts by the speech model.
    # Repartition word timestamps using the original reference text, not old SRT times.
    if len(segments)!=len(cues):
        all_words=[w for seg in segments for w in seg.get('words',[])]
        reference=''.join(text_key(c[3]) for c in cues)
        observed=''.join(text_key(w.get('word','')) for w in all_words)
        if observed!=reference:
            raise ValueError('定位文本与参考稿不一致，请检查配音和字幕文字。')
        rebuilt=[];pos=0
        for cue in cues:
            target=text_key(cue[3]);selected=[];matched=''
            while len(matched)<len(target) and pos<len(all_words):
                w=all_words[pos];pos+=1;selected.append(w);matched+=text_key(w.get('word',''))
            if matched!=target:
                raise ValueError(f'第{cue[0]}句跨越语音模型词边界，无法安全分句；请检查参考稿。')
            rebuilt.append({'words':selected})
        segments=rebuilt
    aligned=[];rows=[];ids=[];last=0.
    for cue,seg in zip(cues,segments):
        ident,_,_,text=cue
        words=seg.get('words',[])
        if not words or text_key(''.join(w['word'] for w in words))!=text_key(text):raise ValueError(f'第{ident}句未能完整定位文字；请核查这一句的配音与稿件。原SRT的旧时间不需要匹配配音。')
        if join_subwords:
            # A model may return a positive cue span while collapsing most of
            # its words onto one zero-duration boundary. Joining those words
            # would hide an untrustworthy sentence time and create extreme
            # picture acceleration downstream.
            collapsed=sum(float(w['end'])==float(w['start']) for w in words)
            if len(words)>=5 and collapsed>=max(3,math.ceil(len(words)*.4)):
                raise ValueError(f'第{ident}句词级定位大量零时长，须与相邻句重新定位。')
            grouped=[];pending='';pending_start=None
            for w in words:
                a,b=float(w['start']),float(w['end'])
                if not all(map(math.isfinite,(a,b))) or a<0 or b<a or b>duration+.03:raise ValueError('定位时间无效。')
                if b==a:
                    pending+=w['word'];pending_start=a if pending_start is None else min(pending_start,a)
                else:
                    grouped.append(dict(word=pending+w['word'],start=min(a,pending_start) if pending_start is not None else a,end=b));pending='';pending_start=None
            if pending:
                if not grouped:raise ValueError(f'第{ident}句没有有效定位时长，已停止。旧SRT时间不需要匹配配音。')
                grouped[-1]['word']+=pending;grouped[-1]['end']=max(grouped[-1]['end'],pending_start)
            words=grouped
        for w in words:
            a,b=float(w['start']),float(w['end'])
            if not all(map(math.isfinite,(a,b))) or a<last-.001 or a<0 or b<=a or b>duration+.03:raise ValueError(f'第{ident}句的模型定位出现零时长、重叠或越界；旧SRT时间不需要匹配配音，须核查这一句的定位结果。')
            last=b;rows.append(dict(word=w['word'],start=a,end=b));ids.append(ident)
        aligned.append((ident,float(words[0]['start']),float(words[-1]['end']),text))
    return aligned,rows,ids

def _worker_run(request,folder,cancel,progress):
    if cancel.is_set():raise Cancelled()
    log_path=folder/'multilingual.log';status_path=folder/'alignment_progress.txt'
    with log_path.open('w',encoding='utf8') as log:
        env=os.environ.copy();env['PYTHONUTF8']='1';env['PYTHONUNBUFFERED']='1';env['PATH']=str(Path(executable('ffmpeg')).parent)+os.pathsep+env.get('PATH','')
        process=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),str(request)],stdout=log,stderr=subprocess.STDOUT,env=env,creationflags=0x08000000 if os.name=='nt' else 0)
        last='';tick=time.monotonic()
        try:
            while process.poll() is None:
                if cancel.is_set():raise Cancelled()
                try:status=status_path.read_text(encoding='utf8')
                except OSError:status='正在准备本地定位组件'
                if status!=last or time.monotonic()-tick>=20:
                    progress(status+'（可停止）');last=status;tick=time.monotonic()
                time.sleep(.2)
        finally:
            if process.poll() is None:
                if os.name=='nt':subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                else:process.terminate()
                process.wait()
    if process.returncode:
        detail=log_path.read_text(encoding='utf8',errors='replace')[-1500:]
        raise RuntimeError(failure_message(detail)+' 详细日志：'+str(log_path)+'\n'+detail)

def english_reference(cues):
    """Use English lines from a separately-lined bilingual reference, without translation."""
    output=[]
    for ident,a,b,text in cues:
        if re.search('[\u3400-\u9fff]',text):
            lines=[line for line in text.splitlines() if re.search('[a-zA-Z]',line) and not re.search('[\u3400-\u9fff]',line)]
            if not lines:raise ValueError(f'第{ident}句没有可单独使用的英文行；请选择与英语配音对应的英文参考稿。无需先改配音时间轴。')
            text='\n'.join(lines)
        output.append((ident,a,b,text))
    return output

def _reliable_span(cue,segment,duration):
    """Use only measured, non-collapsed neighbour speech as a clip boundary."""
    words=segment.get('words',[])
    if not words or text_key(''.join(w.get('word','') for w in words))!=text_key(cue[3]):return None
    try:
        starts=[float(w['start']) for w in words];ends=[float(w['end']) for w in words]
    except (KeyError,TypeError,ValueError):return None
    if not all(math.isfinite(v) and 0<=v<=duration+.03 for v in starts+ends):return None
    if any(b<a for a,b in zip(starts,ends)):return None
    if len(words)>=2 and sum(b==a for a,b in zip(starts,ends))>=max(2,math.ceil(len(words)*.4)):return None
    if not any(b>a for a,b in zip(starts,ends)):return None
    if any(starts[i]<ends[i-1]-.001 for i in range(1,len(words))):return None
    return starts[0],ends[-1]

def _local_retry(cues,original,index,audio,folder,cancel,progress,language,duration):
    """Realign only the failed sentence plus measured neighbouring speech."""
    segments=original.get('segments',[])
    if len(segments)!=len(cues):raise ValueError('无法从整段定位确定局部语音边界，请核查配音和定位参考稿。')
    # One collapsed cue often drags its immediate neighbours to the same
    # timestamp. Search a few sentences outward for actual acoustic anchors.
    left=next((i for i in range(index-1,max(-1,index-6),-1)
               if _reliable_span(cues[i],segments[i],duration)),index)
    right_anchor=next((i for i in range(index+1,min(len(cues),index+6))
                       if _reliable_span(cues[i],segments[i],duration)),index)
    right=right_anchor+1
    before=_reliable_span(cues[left],segments[left],duration) if left<index else None
    after=_reliable_span(cues[right_anchor],segments[right_anchor],duration) if right_anchor>index else None
    if not before or not after or after[1]-before[0]<.5:
        raise ValueError('相邻句没有可信的语音边界，无法安全裁出局部音频。')
    start=max(0.,before[0]-.25);end=min(duration,after[1]+.25)
    if left and (outside:=_reliable_span(cues[left-1],segments[left-1],duration)):
        start=max(start,outside[1])
    if right<len(cues) and (outside:=_reliable_span(cues[right],segments[right],duration)):
        end=min(end,outside[0])
    if end-start<.5 or end-start>45:raise ValueError('局部音频范围过短或过长，无法安全重新定位。')
    local=folder/'alignment_local';local.mkdir(exist_ok=True)
    clip=local/'voice_window.wav'
    run([executable('ffmpeg'),'-v','error','-y','-ss',f'{start:.6f}','-t',f'{end-start:.6f}',
         '-i',str(audio),'-vn','-ac','1','-ar','16000',str(clip)],cancel)
    request=local/'alignment_request.json'
    lines=[re.sub('<[^>]*>','',c[3]).replace('\n',' ').strip() for c in cues[left:right]]
    request.write_text(json.dumps(dict(audio=str(clip),text='\n'.join(lines),
                                  language=('zh' if language=='yue' else language)),ensure_ascii=False),encoding='utf8')
    progress(f'第{cues[index][0]}句相邻合并仍异常，正在用原配音局部片段重新定位（可停止）')
    _worker_run(request,local,cancel,progress)
    result=json.loads((local/'multilingual_result.json').read_text(encoding='utf8'))
    # Validate local word boundaries before shifting measured clip times back
    # to the original audio clock. No SRT timestamps enter this calculation.
    validate(cues[left:right],result,end-start,join_subwords=True)
    local_segments=result['segments']
    if len(local_segments)!=right-left:
        words=[w for s in local_segments for w in s.get('words',[])]
        local_segments=[];pos=0
        for cue in cues[left:right]:
            key=text_key(cue[3]);selected=[];matched=''
            while len(matched)<len(key) and pos<len(words):
                w=words[pos];pos+=1;selected.append(w);matched+=text_key(w['word'])
            if matched!=key:raise ValueError('局部语音词边界无法对应原字幕。')
            local_segments.append({'words':selected})
    translated=[{'words':[dict(w,start=float(w['start'])+start,end=float(w['end'])+start)
                         for w in seg['words']]} for seg in local_segments]
    combined=dict(original,segments=segments[:left]+translated+segments[right:])
    aligned,rows,ids=validate(cues,combined,duration,join_subwords=True)
    # The rescued window must still contain the measured neighbour speech.
    if aligned[left][1]>before[0]+.5 or aligned[right-1][2]<after[1]-.5:
        raise ValueError('局部重定位与相邻配音不一致，须人工核对。')
    return combined,aligned,rows,ids,dict(start=start,end=end,from_cue=cues[left][0],to_cue=cues[right-1][0])

def align(cues,audio,folder,cancel,progress,language,duration):
    if language not in LANGUAGES:raise ValueError('此语言尚未接入自动定位，请提供已校对的配音SRT。')
    if language=='en':cues=english_reference(cues)
    folder=Path(folder);request=folder/'alignment_request.json'
    text='\n'.join(re.sub('<[^>]*>','',c[3]).replace('\n',' ').strip() for c in cues)
    if any(not text_key(c[3]) for c in cues):raise ValueError('参考稿含空句。')
    request.write_text(json.dumps(dict(audio=str(Path(audio).resolve()),text=text,language=('zh' if language=='yue' else language)),ensure_ascii=False),encoding='utf8')
    _worker_run(request,folder,cancel,progress)
    result=json.loads((folder/'multilingual_result.json').read_text(encoding='utf8'))
    initial=result;rescue_info=None
    try:
        try:
            aligned,rows,ids=validate(cues,result,duration,join_subwords=True)
        except ValueError as first:
            match=re.search(r'第(\d+)句(?:没有有效定位时长|词级定位大量零时长)',str(first))
            if not match or len(cues)<2:raise
            index=next((i for i,c in enumerate(cues) if str(c[0])==match.group(1)),None)
            if index is None:raise
            # Retry once with the failed cue and its neighbours in one reference line.
            # Keep the complete audio and reference context; never invent timestamps.
            left=max(0,index-1);right=min(len(cues),index+2)
            lines=text.split('\n')
            retry_text='\n'.join(lines[:left]+[' '.join(lines[left:right])]+lines[right:])
            retry_folder=folder/'alignment_retry';retry_folder.mkdir(exist_ok=True)
            retry_request=retry_folder/'alignment_request.json'
            data=json.loads(request.read_text(encoding='utf8'));data['text']=retry_text
            retry_request.write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
            progress(f'第{cues[index][0]}句定位异常，正在联合相邻句重新定位（可停止）')
            _worker_run(retry_request,retry_folder,cancel,progress)
            result=json.loads((retry_folder/'multilingual_result.json').read_text(encoding='utf8'))
            # Force text-based repartition even if the model returns the original count.
            retry_words=[w for seg in result.get('segments',[]) for w in seg.get('words',[])]
            result=dict(result,segments=[{'words':retry_words}])
            try:
                aligned,rows,ids=validate(cues,result,duration,join_subwords=True)
                rescue_info=dict(method='adjacent_merge',cue=cues[index][0])
            except ValueError as merged_error:
                try:
                    result,aligned,rows,ids,window=_local_retry(cues,initial,index,audio,folder,cancel,progress,language,duration)
                    rescue_info=dict(method='local_audio_realign',cue=cues[index][0],window=window,review_required=True)
                except ValueError as local_error:
                    raise ValueError(f'{merged_error} 局部原配音重定位也未通过：{local_error}') from local_error
    except ValueError as exc:
        (folder/'alignment_diagnostics.json').write_text(json.dumps(dict(status='failed',language=language,error=str(exc),reference_times_ignored=True,advice='请核对本次配音与SRT文字，并提供原配音及此诊断文件；无需先重新生成配音。'),ensure_ascii=False,indent=2),encoding='utf8')
        raise ValueError(str(exc)+' 定位诊断：'+str(folder/'alignment_diagnostics.json')) from exc
    (folder/'alignment_diagnostics.json').write_text(json.dumps(dict(status='completed',language=language,reference_times_ignored=True,rescue=rescue_info,reference_cues=cues,aligned_cues=aligned),ensure_ascii=False,indent=2),encoding='utf8')
    (folder/'words.json').write_text(json.dumps(dict(backend='stable-ts-cpu',model=result.get('_yangning_model','unknown'),reference_guided=True,zero_duration_units_grouped=sum(float(w['end'])==float(w['start']) for seg in result.get('segments',[]) for w in seg.get('words',[])),language=language,words=rows,cue_ids=ids),ensure_ascii=False,indent=2),encoding='utf8')
    progress('多语言字词组定位完成，开始分析自然停顿')
    return aligned

def worker(request):
    folder=Path(request).parent
    def status(s):
        tmp=folder/'alignment_progress.writing';tmp.write_text(s,encoding='utf8');tmp.replace(folder/'alignment_progress.txt')
    status('检查多语言本地组件')
    import stable_whisper
    import torch
    torch.set_num_threads(max(1,min(4,os.cpu_count() or 1)))
    data=json.loads(Path(request).read_text(encoding='utf8'))
    base=Path(os.environ['YANGNING_DATA_ROOT']) if os.environ.get('YANGNING_DATA_ROOT') else Path(os.environ.get('LOCALAPPDATA',Path.home()/'.cache'))/'YangNingStudio'
    cache=base/'models';cache.mkdir(parents=True,exist_ok=True)
    from model_cache import load_stable_model
    model,model_name=load_with_fallback(stable_whisper,cache,status)
    def update(done,total):status(f'本地多语言定位 {min(100,round(100*done/max(total,.01)))}%')
    status('正在按参考稿定位配音；电脑速度决定用时')
    result=model.align(data['audio'],data['text'],language=data['language'],original_split=True,regroup=False,verbose=None,progress_callback=update)
    if result is None:raise RuntimeError('未能定位，请检查配音与参考稿。')
    output=result.to_dict();output['_yangning_model']=model_name
    (folder/'multilingual_result.json').write_text(json.dumps(output,ensure_ascii=False),encoding='utf8')
    status('定位完成，检查逐句时间轴')
def is_memory_error(exc):
    message=str(exc).lower()
    return isinstance(exc,MemoryError) or any(x in message for x in
        ('not enough memory','out of memory','defaultcpuallocator','cannot allocate memory','winerror 1455'))

def failure_message(detail):
    if is_memory_error(detail):
        return '定位失败：可用内存或虚拟内存不足。请关闭其他软件，重启后重试。'
    if any(x in detail.lower() for x in ('winerror 1114','winerror 126','c10.dll','dll load failed')):
        return '定位失败：PyTorch运行组件无法加载。请运行 REPAIR_ALIGNMENT.bat；若仍失败，请提供日志。'
    return '多语言定位失败，请查看日志中的具体原因。'

def load_with_fallback(stable_whisper,cache,status):
    # Keep alignment quality consistent with 0.10.2; never silently downgrade.
    from model_cache import load_stable_model
    status('加载多语言模型 small；首次下载约460MB，之后复用')
    return load_stable_model(stable_whisper,'small',cache,device='cpu'),'small'

if __name__=='__main__':
    if '--alignment-ready' in sys.argv:worker(sys.argv[1])
    else:
        from alignment_runtime import launch
        sys.exit(launch(sys.argv[1]))

