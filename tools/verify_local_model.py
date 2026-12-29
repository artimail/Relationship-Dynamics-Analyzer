"""One bounded synthetic request, only to an Ollama owned by the processor."""
import json
import os
from dataclasses import replace


def verify(config):
    from app.desktop.ollama_owner import start_owned_runtime
    from app.llm.ollama_client import OllamaClient
    from app.analysis.language import check_language
    child=None
    try:
        child=start_owned_runtime()
        client=OllamaClient(replace(config,mode='private',model='qwen3:8b',num_ctx=8192,num_predict=256,temperature=.1,request_timeout=120))
        info=client.ensure_local_model()
        schema={'type':'object','properties':{'observation':{'type':'string','minLength':1,'maxLength':180}},'required':['observation'],'additionalProperties':False}
        content,metrics,seconds=client.chat('Данные полностью вымышленные. Верни JSON с одним кратким наблюдением на русском языке, без догадок о мотивах.',
            {'P1':'Сегодня устал, давай поговорим завтра.','P2':'Хорошо, отдыхай. Завтра я готова тебя выслушать.'},schema)
        value=json.loads(content)
        if set(value)!={'observation'} or not isinstance(value['observation'],str) or not 1<=len(value['observation'])<=180:raise ValueError('invalid_model_json')
        check_language({'narrative':value['observation']},'ru')
        from app.desktop.winpipe import process_sid
        return {'passed':True,'model':info['model'],'digest':info['digest'],'context':8192,'seconds':round(seconds,3),'eval_count':metrics.get('eval_count'),'synthetic_only':True,'owner_verified':True,'owner_sid':process_sid(os.getpid()),'port':client.port}
    except Exception as error:
        code=str(error) if type(error) is ValueError and str(error).isascii() and str(error).replace('_','').isalnum() else 'model_verification_failed'
        return {'passed':False,'model':'qwen3:8b','error':code,'synthetic_only':True}
    finally:
        if child and child.poll() is None:child.terminate();child.wait(timeout=10)
