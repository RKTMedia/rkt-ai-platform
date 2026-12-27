"""Configured Comfy pipelines and their installed components, not claimed residency."""
import json, re, struct
from functools import lru_cache
from pathlib import Path


def _component(root,name,role):
    row={'role':role,'file':name}
    if not name or Path(name).is_absolute() or '..' in Path(name).parts:return row
    for folder in ('diffusion_models','unet','unet_gguf','text_encoders','clip','vae','loras'):
        p=root/folder/name
        if not p.is_file():continue
        stat=p.stat()
        return dict(_file_details(str(p),stat.st_size,stat.st_mtime_ns),**row,installed=True)
    row['installed']=False
    return row


@lru_cache(maxsize=128)
def _file_details(path,size,stamp):
        p=Path(path);name=p.name;row={'size_bytes':size}
        q=re.search(r'(?:^|[-_.])(IQ\d(?:_[A-Z0-9]+)+|Q\d(?:_[A-Z0-9]+)+|INT8|FP8|BF16|F16|F32)(?=[-_.]|$)',name,re.I)
        if q:row['quantization']=q.group(1).upper()
        if p.suffix.lower()=='.safetensors':
            try:
                with p.open('rb') as f:
                    n=struct.unpack('<Q',f.read(8))[0]
                    if n<=16*1024*1024:
                        meta=json.loads(f.read(n)).get('__metadata__',{})
                        for k in ('modelspec.architecture','architecture','model_type'):
                            if meta.get(k):row['architecture']=str(meta[k])[:150];break
            except (OSError,ValueError,TypeError,struct.error):pass
        return row


def catalog(c,details=False):
    from rkt_agent.wan import graph
    m=c.get('media',{});root=Path(c['paths']['comfy_root'])/'models';q=m.get('qwen',{})
    pipelines=[]
    if q.get('quality'):
        pipelines.append(('Omni · '+q.get('family','configured'),'image',
            [('model',q['quality']),('encoder',q.get('encoder')),('vae',q.get('vae')),('turbo_lora',q.get('turbo_lora'))],
            {'quality_steps':35,'turbo_steps':8}))
    for kind,ref in (('T2V',None),('I2V','reference.png')):
        g=graph('', '', 832,480,81,1,'catalog',ref)
        parts=[]
        for node in g.values():
            inp=node['inputs'];typ=node['class_type']
            for key,role in (('unet_name','model'),('clip_name','encoder'),('vae_name','vae'),('lora_name','lora')):
                if key in inp:parts.append((role,inp[key]))
        pipelines.append(('Wan 2.2 · '+kind+' A14B','video',parts,
                          {'fast_steps':4,'quality_steps':20,'native_fps':16,'default_output_fps':30,'default_output_resolution':720}))
    result=[]
    for name,kind,parts,opts in pipelines:
        components=[_component(root,n,r) if details else {'role':r,'file':n} for r,n in parts if n]
        primary=next((x for x in components if x['role']=='model'),{})
        result.append({'id':'ComfyUI · '+name,'backend':'comfy','kind':kind,'configured':True,
                       'resident':None,'state':'configured','architecture':name.split(' · ')[0],
                       'quantization':primary.get('quantization'),'size_bytes':primary.get('size_bytes'),
                       'runtime_options':opts,'components':components})
    return result
