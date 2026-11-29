"""UI-independent job normalization and explicit task state transitions."""
from pathlib import Path
from engine import prepare,render,Cancelled,playback_speed
from multilingual import LANGUAGES

def normalize(job):
    job=dict(job)
    job['speed']=playback_speed(job)
    # Existing projects retain their saved stable mode. New UI projects
    # explicitly select adaptive picture matching without added pauses.
    if job.get('picture_fit')=='trim':job['picture_fit']='smooth'
    job.setdefault('picture_fit','smooth')
    if job['picture_fit'] not in ('smooth','adaptive'):
        raise ValueError('未知的画面时长匹配方式。')
    # Removed features cannot be re-enabled by old queues or imported jobs.
    job.update(denoise=False,separate=False,mute=False)
    job.pop('clean_mode',None)
    if job.get('audio_profile') not in (None,'off','v11','v11_deep'):raise ValueError('未知的声音处理选项。')
    job['audio_separate']=job.get('audio_separate') is True
    job['erase_method']='off';job['shots']='';job.pop('_cleanup_profile',None)
    if not job.get('audio') and job.get('video'):
        job['audio']=job['video']  # Reuse the source video's audio when no replacement is selected.
    job.setdefault('language','en');job.setdefault('alignment','auto')
    # Old Cantonese projects had direct alignment and no Chinese reference.
    job.setdefault('cantonese_alignment','direct')
    if job['alignment'] in ('auto','english'):
        job['alignment']='multi' if job['language'] in LANGUAGES else 'timed'
    if job.get('cantonese_alignment','chinese') not in ('chinese','direct'):
        raise ValueError('粤语定位方式无效。')
    if job['language']=='yue' and job['alignment']=='multi' and job.get('cantonese_alignment','chinese')=='chinese':
        if not job.get('chinese_srt') or not Path(job['chinese_srt']).is_file():
            raise ValueError('粤语中文辅助定位需要导入中文参考 SRT；也可在更多设置中选择粤语直接定位。')
    if not job.get('target_srt'):
        if job['alignment'] in ('english','multi'):job['target_srt']=job.get('source_srt','')
        else:raise ValueError('已校对时间轴模式或未列出的语言，请在更多设置中选择匹配配音的SRT。')
    for key,label in [('video','原视频'),('audio','目标配音'),('source_srt','原视频SRT'),('target_srt','配音参考SRT')]:
        if not job.get(key) or not Path(job[key]).is_file():raise ValueError('请选择有效的'+label+'文件。')
    if job.get('alignment_reference_srt'):
        if job['alignment']!='multi' or not Path(job['alignment_reference_srt']).is_file():
            raise ValueError('请提供有效的配音定位参考 SRT，并选择多语言自动定位。')
    if not job.get('output'):raise ValueError('请选择输出文件夹。')
    return job

def execute(job,cancel,emit,export=True):
    """Emit terminal states even if validation/alignment fails. Never requeue failure."""
    ident=job['id']
    def state(label,**extra):emit(('state',ident,label,extra))
    def progress(s):emit(('progress',ident,s))
    state('检查素材',error='',analysis=None,result=None)
    try:
        job=normalize(job)
        if cancel.is_set():raise Cancelled()
        if job.get('sequence'):
            from sequence_vnext import process
            state('正在生成整片合成预览' if (not export or job.get('_sequence_preview',False)) else '正在导出')
            folder=process(job,cancel,progress,preview=not export or job.get('_sequence_preview',False))
            if not export or job.get('_sequence_preview',False):
                from project_vnext import preview_key
                emit(('sequence_preview_ready',preview_key(job),str(Path(folder)/'video.mp4')))
            state('完成·检查通过',analysis=folder,result=folder)
            if not export or job.get('_sequence_preview',False):progress('范围试看已生成，不是完整导出：'+str(folder))
            else:
                import json
                report=json.loads((Path(folder)/'report.json').read_text(encoding='utf8'))
                for item in report['results']:progress(item['label']+'已保存：'+item['path'])
            return folder
        progress('开始检查与分析；任务已启动')
        folder=prepare(job,cancel,progress)
        state('待导出',analysis=folder)
        if export:
            if cancel.is_set():raise Cancelled()
            state('正在导出',analysis=folder)
            render(folder,cancel,progress)
            state('完成·检查通过',analysis=folder,result=folder)
            progress('处理完成：'+str(Path(folder)/'video.mp4'))
        else:progress('分析完成，可试听原配音/优化配音。')
        return folder
    except Cancelled:
        state('已停止',error='用户停止了任务');progress('已停止；原始素材未修改。')
    except Exception as e:
        state('失败',error=str(e));progress('失败：'+str(e))
    return None
