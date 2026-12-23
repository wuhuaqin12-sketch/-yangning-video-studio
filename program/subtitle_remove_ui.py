"""Small independent window: choose video, select rows, preview, export."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from media import Cancelled
from roi_picker import RegionDialog, stamp
from subtitle_remove import remove_subtitles


class SubtitleRemovalDialog:
    def __init__(self,app):
        self.app=app
        self.win=tk.Toplevel(app.root)
        self.win.title('去字幕 · 独立工具')
        self.win.geometry(f'{min(760,app.root.winfo_screenwidth()-80)}x{min(450,app.root.winfo_screenheight()-80)}')
        self.win.minsize(540,390)
        self.win.transient(app.root)
        self.win.protocol('WM_DELETE_WINDOW',self.close)
        self.running=False
        self.regions=[]
        self.source_stamp=None
        self.at=0.0
        self.last_file=''
        self.source=tk.StringVar(value='')
        self.destination=tk.StringVar(value=app.v['output'].get())
        self.full_width=tk.BooleanVar(value=True)
        self.info=tk.StringVar(value='未框选字幕。')
        self.status=tk.StringVar(value='只去原字幕，保留画幅、时长和原声音轨；不需要SRT或外语配音。')
        page=ttk.Frame(self.win,padding=16);page.pack(fill='both',expand=True)
        ttk.Label(page,text='去字幕',font=('Microsoft YaHei UI',19,'bold')).pack(anchor='w')
        ttk.Label(page,text='沿用原来的文字与描边修复；不会改变视频制作项目。',wraplength=680).pack(anchor='w',pady=(2,10))

        first=ttk.LabelFrame(page,text='① 选择视频',padding=8);first.pack(fill='x',pady=4)
        entry=ttk.Entry(first,textvariable=self.source);entry.pack(side='left',fill='x',expand=True)
        self.choose_button=ttk.Button(first,text='选择视频',command=self.pick);self.choose_button.pack(side='left',padx=(6,0))

        second=ttk.LabelFrame(page,text='② 框选字幕',padding=8);second.pack(fill='x',pady=4)
        row=ttk.Frame(second);row.pack(fill='x')
        self.select_button=ttk.Button(row,text='框选 / 添加字幕行',command=self.select_region);self.select_button.pack(side='left')
        self.clear_button=ttk.Button(row,text='清空选框',command=self.clear);self.clear_button.pack(side='left',padx=6)
        ttk.Label(second,textvariable=self.info,wraplength=650).pack(anchor='w',pady=(6,0))
        ttk.Label(second,text='横向自动铺满，只框住文字及描边的上下范围。上下有多处文字可分别框选。',wraplength=650).pack(anchor='w')

        third=ttk.LabelFrame(page,text='③ 预览并导出',padding=8);third.pack(fill='x',pady=4)
        row=ttk.Frame(third);row.pack(fill='x',pady=(0,6))
        ttk.Label(row,text='保存到').pack(side='left',padx=(0,6))
        destination_entry=ttk.Entry(row,textvariable=self.destination);destination_entry.pack(side='left',fill='x',expand=True)
        self.destination_button=ttk.Button(row,text='选择文件夹',command=self.pick_destination);self.destination_button.pack(side='left',padx=(6,0))
        row=ttk.Frame(third);row.pack(fill='x')
        self.preview_button=ttk.Button(row,text='预览15秒（可选）',command=lambda:self.start(True));self.preview_button.pack(side='left')
        self.export_button=ttk.Button(row,text='导出无字幕视频',style='Primary.TButton',command=lambda:self.start(False));self.export_button.pack(side='left',padx=6)
        self.stop_button=ttk.Button(row,text='停止',command=self.stop);self.stop_button.pack(side='left')
        self.open_button=ttk.Button(row,text='打开成片位置',command=self.open_result);self.open_button.pack(side='left',padx=6)
        ttk.Label(page,textvariable=self.status,wraplength=680).pack(anchor='w',pady=(8,2))
        self.bar=ttk.Progressbar(page,mode='indeterminate');self.bar.pack(fill='x')
        self.controls=(entry,self.choose_button,self.select_button,self.clear_button,destination_entry,self.destination_button,self.preview_button,self.export_button)
        self.source.trace_add('write',self.source_changed)
        self.refresh()
        self.win.update_idletasks();self.win.grab_set()

    def pick(self):
        if self.running:return
        path=filedialog.askopenfilename(parent=self.win,filetypes=[('视频文件','*.mp4 *.mov *.mkv *.avi *.webm'),('所有文件','*.*')])
        if path:self.source.set(path)

    def source_changed(self,*_):
        self.clear()
        self.last_file=''
        self.status.set('请选择字幕区域；原视频不会被覆盖。')
        self.refresh()

    def pick_destination(self):
        if self.running:return
        path=filedialog.askdirectory(parent=self.win,initialdir=self.destination.get() or None)
        if path:self.destination.set(path)

    def clear(self):
        if self.running:return
        self.regions=[];self.source_stamp=None;self.at=0.0
        self.info.set('未框选字幕。')
        self.refresh()

    def refresh(self):
        if not hasattr(self,'controls'):return
        for control in self.controls:
            control.state(['disabled' if self.running else '!disabled'])
        if not self.running:
            selected=bool(self.source.get()) and Path(self.source.get()).is_file()
            if not selected:self.select_button.state(['disabled'])
            if not selected or not self.regions:
                self.preview_button.state(['disabled']);self.export_button.state(['disabled'])
            if not self.regions:self.clear_button.state(['disabled'])
        self.stop_button.state(['!disabled' if self.running else 'disabled'])
        self.open_button.state(['!disabled' if self.last_file and Path(self.last_file).is_file() else 'disabled'])

    def select_region(self):
        if self.running or self.app.busy:return
        try:
            if not Path(self.source.get()).is_file():raise ValueError('请先选择视频。')
            # Same frame picker, separate variables. Never writes the production
            # project's video path, ROI, appearance, SRT or preview approval.
            dialog=RegionDialog(self.app.sequence_panel,'portrait',source_var=self.source,
                full_width_var=self.full_width,initial_at=self.at,on_accept=self.add_region,parent=self.win)
            dialog.win.transient(self.win)
            # The parent is modal; temporarily give the nested region picker
            # the grab, restoring it when that picker closes.
            dialog.win.update_idletasks();dialog.win.grab_set()
            def restore(event):
                if event.widget==dialog.win and self.win.winfo_exists():self.win.grab_set()
            dialog.win.bind('<Destroy>',restore,add='+')
            return dialog
        except Exception as e:messagebox.showerror('字幕区域',str(e),parent=self.win)

    def add_region(self,roi,at,source_stamp):
        if stamp(self.source.get())!=source_stamp:
            raise ValueError('原视频已更换，请重新框选字幕。')
        if self.source_stamp is not None and self.source_stamp!=source_stamp:
            self.clear()
        self.source_stamp=source_stamp
        if roi not in self.regions:self.regions.append(roi)
        self.at=at
        self.info.set(f'已选 {len(self.regions)} 处字幕行 · 预览从 {at:.1f} 秒开始')
        self.status.set('可直接导出，也可先预览15秒。')
        self.refresh()

    def start(self,preview):
        if self.running or self.app.busy:return
        try:
            source=self.source.get();destination=self.destination.get();regions=tuple(self.regions);at=self.at
            selected_stamp=self.source_stamp
            if not regions:raise ValueError('请先框选字幕行。')
            if selected_stamp!=stamp(source):raise ValueError('原视频已更换，请重新框选字幕。')
            if not destination.strip():raise ValueError('请选择保存文件夹。')
        except Exception as e:
            messagebox.showerror('去字幕',str(e),parent=self.win);return
        self.running=True;self.refresh();self.bar.start(15)
        self.status.set('正在处理15秒预览…' if preview else '正在去除字幕，请等待，可以随时停止。')
        def work():
            def emit(kind,value):self.app.events.put(('utility_dialog_event',self,kind,value))
            try:
                result=remove_subtitles(source,regions,destination,self.app.stop,preview=preview,start=at,
                    source_stamp=selected_stamp,progress=lambda s:emit('progress',s))
                emit('complete',result)
            except Cancelled:emit('cancelled','已停止，原视频未改变。')
            except Exception as e:emit('failed',str(e))
        self.app.worker(work)

    def receive(self,kind,value):
        if not self.win.winfo_exists():return
        if kind=='progress':
            self.status.set(value);return
        self.running=False;self.bar.stop();self.refresh()
        if kind=='complete':
            if value['preview']:
                self.status.set('预览完成，请查看文字残留及画面细节。')
            else:
                self.last_file=value['path'];self.refresh()
                self.status.set('去字幕完成：'+Path(value['path']).name+'（'+value['audio_mode']+'）')
            if not value['changed_mask_pixels']:
                messagebox.showwarning('没有检测到白字描边','请检查选框和原字幕颜色；结果不代表一定去除成功。',parent=self.win)
            return value['path']
        self.status.set(value)
        if kind=='failed':messagebox.showerror('去字幕失败',value,parent=self.win)

    def stop(self):
        if self.running:
            self.status.set('正在停止，请等待当前步骤退出…')
            self.app.request_stop()

    def open_result(self):
        if self.last_file and Path(self.last_file).is_file():
            from app import open_path
            open_path(Path(self.last_file).parent)

    def close(self):
        if self.running or self.app.busy:
            messagebox.showinfo('正在处理','请等待当前处理完成，或先停止。',parent=self.win);return
        self.win.grab_release();self.win.destroy()


def show(app):
    if app.busy:
        messagebox.showinfo('正在处理','请等待当前任务完成，或先停止。',parent=app.root);return
    return SubtitleRemovalDialog(app)
