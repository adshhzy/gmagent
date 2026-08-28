"""Shared fixed-path logging for GM Agent."""
from __future__ import annotations
import json, logging, threading, time
from collections import defaultdict
from logging.handlers import WatchedFileHandler
from pathlib import Path
from typing import Any

LOG_DIR=Path('/opt/ai/gmagent/logs'); SERVICE='gmagent'; _lock=threading.Lock(); _values=defaultdict(int); _durations=[]; _started=time.monotonic(); _middleware={}
def configure() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True); root=logging.getLogger()
    if not any(getattr(h,'_gm_error',False) for h in root.handlers):
        h=WatchedFileHandler(LOG_DIR/'error.log',encoding='utf-8'); h._gm_error=True; h.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s')); root.addHandler(h); root.setLevel(logging.INFO)
def emit(typ:str,message:str,**fields:Any)->None:
    LOG_DIR.mkdir(parents=True,exist_ok=True); row={'timestamp':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'service':SERVICE,'log_topic':SERVICE,'log_kind':'run','log_schema':'ai.log.v1','level':'INFO','type':typ,'message':message,**fields}
    with (LOG_DIR/'run.log').open('a',encoding='utf-8') as f:f.write(json.dumps(row,ensure_ascii=False,separators=(',',':'))+'\n')
def observe_llm(duration_ms:int,success:bool,provider:str,model:str)->None:
    with _lock:
        _values['request_total']+=1;_values['success_total' if success else 'failed_total']+=1;_values['5ms' if duration_ms<=5 else '20ms' if duration_ms<=20 else '100ms' if duration_ms<=100 else 'over_100ms']+=1;_durations.append(duration_ms);_values['provider']=provider;_values['model']=model
def observe_middleware(action:str,component:str,duration_ms:int,success:bool)->None:
    with _lock:
        values,durations,started=_middleware.setdefault((action,component),(defaultdict(int),[],time.monotonic()))
        values['request_total']+=1; values['success_total' if success else 'failed_total']+=1; values['5ms' if duration_ms<=5 else '20ms' if duration_ms<=20 else '100ms' if duration_ms<=100 else 'over_100ms']+=1; durations.append(duration_ms)
def _flush()->None:
    global _values,_durations,_started
    with _lock:
        if not _durations:return
        emit('event','llm_client minute summary',action='llm_request_summary',component='llm_client',window_seconds=max(1,int(time.monotonic()-_started)),duration_ms_avg=int(sum(_durations)/len(_durations)),duration_ms_max=max(_durations),**_values);_values=defaultdict(int);_durations=[];_started=time.monotonic()
        for (action,component),(values,durations,started) in list(_middleware.items()):
            if durations: emit('event',component+' minute summary',action=action,component=component,window_seconds=max(1,int(time.monotonic()-started)),duration_ms_avg=int(sum(durations)/len(durations)),duration_ms_max=max(durations),**values)
            _middleware[(action,component)]=(defaultdict(int),[],time.monotonic())
def start()->None:
    configure()
    def run():
        while True: time.sleep(60);_flush()
    threading.Thread(target=run,name='log-minute-summary',daemon=True).start()
