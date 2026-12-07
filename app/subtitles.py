"""Align a reviewed subtitle script to speech, and segment new material at Chinese word boundaries."""
import ctypes
import re
from functools import lru_cache

PUNCT = '，、。！？；：,.?!'
DIGITS = dict(zip('零〇一幺二两三四五六七八九', (0,0,1,1,2,2,3,4,5,6,7,8,9)))
UNITS = {'十':10,'百':100,'千':1000,'万':10000}
NUM = '[零〇一幺二两三四五六七八九十百千万]+'
PROTECTED = ('平台扣点','扣点','库存成本','料体','油膜感','打底衫','羽绒服','羊驼毛','白鹅绒','两千来块钱','一点点','厚敷','厚度','毛毛绒','斜纹软牛仔','充绒量','零售价','微喇','不起球','所见即所得','不敢买','入门级','羊毛大衣','小高跟')
ENDING = set('吗呢吧呀的了啊嘛呗么哇噢呐啦哟')
CONNECT = ('但是','而且','因为','所以','如果','其实','平台','库存','税啊','你就','我们','我都','只是','它是','今天','你看','每个','不是','铺太多','再加上')

def number(match):
    s=match.group()
    if s in ('一','两') or len(s)==1 and s in UNITS and s!='十':
        return s
    if not any(c in UNITS for c in s):
        return ''.join(str(DIGITS[c]) for c in s)
    total=group=digit=0
    for c in s:
        if c in DIGITS: digit=DIGITS[c]
        elif c=='万': total+=(group+digit or 1)*10000;group=digit=0
        else: group+=(digit or 1)*UNITS[c];digit=0
    return str(total+group+digit)

def normalized(text,fixes):
    for old,new in fixes.items():
        text=text.replace(old,new)
    text=re.sub(r'(?<=这个)[零〇一幺二两三四五六七八九]{3,}(?=$|[，。？！])',number,text)
    text=re.sub(NUM+r'(?=块钱|元|件|条|微米|克|号链接|码|折|%|％|块|一支|两支|一只|两只)',number,text)
    return text

@lru_cache(maxsize=1)
def icu():
    lib=ctypes.WinDLL('icu.dll')
    lib.ubrk_open.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_void_p,ctypes.c_int,ctypes.POINTER(ctypes.c_int)]
    lib.ubrk_open.restype=ctypes.c_void_p
    for fn in (lib.ubrk_next,lib.ubrk_close): fn.argtypes=[ctypes.c_void_p]
    lib.ubrk_next.restype=ctypes.c_int
    return lib

def boundaries(text):
    lib=icu(); error=ctypes.c_int()
    units=text.encode('utf-16-le');buf=ctypes.create_string_buffer(units)
    it=lib.ubrk_open(1,b'zh_CN',buf,len(units)//2,ctypes.byref(error))
    if not it or error.value>0:raise RuntimeError(f'中文字词切分失败 {error.value}')
    valid=set(); utf16_to_char={0:0}; pos=0
    for k,c in enumerate(text,1):
        pos+=len(c.encode('utf-16-le'))//2;utf16_to_char[pos]=k
    try:
        while (i:=lib.ubrk_next(it))>=0:valid.add(utf16_to_char[i])
    finally:lib.ubrk_close(it)
    for pattern in [*map(re.escape,PROTECTED),NUM,r'[A-Za-z0-9]+(?:[.%-][A-Za-z0-9]+)*']:
        for m in re.finditer(pattern,text):valid.difference_update(range(m.start()+1,m.end()))
    return valid

def make_captions(words,a,b,fixes,script=None):
    offsets=[0]
    for w in words:offsets.append(offsets[-1]+len(w['text']))
    text=''.join(w['text'] for w in words)
    lines=[]
    if script:
        chunks=[part.partition('→') for part in script.split('|')]
        if ''.join(raw for raw,_,_ in chunks)!=text:
            raise ValueError(f'人工校字幕与原声逐字索引不一致：{text} / {script}')
        pos=0
        for raw,arrow,shown in chunks:
            i=offsets.index(pos);pos+=len(raw);j=offsets.index(pos)
            lines.append((i,j,shown if arrow else normalized(raw,fixes)))
    else:
        valid=boundaries(text); start=0
        for i in range(1,len(words)+1):
            if i<len(words) and not (words[i-1]['display'][-1:] in PUNCT or words[i]['start']-words[i-1]['end']>.4):continue
            if i<len(words) and (offsets[i] not in valid or text[offsets[i]] in ENDING):continue
            j=start
            while offsets[i]-offsets[j]>15:
                candidates=[k for k in range(j+1,i) if offsets[k] in valid and text[offsets[k]] not in ENDING and 3<=offsets[k]-offsets[j]<=15 and offsets[i]-offsets[k]>=3]
                if not candidates:break
                k=min(candidates,key=lambda t:(not text[offsets[t]:].startswith(CONNECT),abs(offsets[t]-offsets[j]-min(12,(offsets[i]-offsets[j])/2))))
                lines.append((j,k,None));j=k
            if j<i:lines.append((j,i,None))
            start=i
    cues=[]
    for i,j,shown in lines:
        if shown is None:shown=normalized(''.join(w['display'] for w in words[i:j]).rstrip('，、。；：,.'),fixes)
        if not shown:continue
        start=max(a,words[i]['start']);end=min(b,max(words[j-1]['end']+.055,start+.14))
        cues.append([start,end,shown])
    for cur,nxt in zip(cues,cues[1:]):
        cur[1]=min(nxt[0],max(cur[1],min(nxt[0]-.015,cur[1]+.16)))
    return [c for c in cues if c[1]-c[0]>.045]
