#!/usr/bin/env python3
"""Lossless Chinese digest typesetting with measured, unbounded card heights."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

FONT = '/System/Library/Fonts/STHeiti Light.ttc'
WIDTH, MARGIN, GAP, PAD = 2400, 64, 32, 32
COL = (WIDTH - 2*MARGIN - 2*GAP)//3
BG, CARD, INK, MUTED, ACCENT = '#e9eef2', '#ffffff', '#162b3b', '#435b69', '#087e83'

def plain(s):
    s = re.sub(r'\[([^]]+)\]\(([^)]+)\)', r'\1（\2）', s)
    for a,b in [('👍','积分 '),('💬','评论 '),('🛰️',''),('🔥',''),('📋','')]:
        s=s.replace(a,b)
    s=re.sub(r'^[#>]+\s*','',s.strip())
    s=re.sub(r'^-\s+','',s)
    return s.replace('**','').replace('`','').strip()

def wrap(text, face, width, draw):
    lines=[]; current=''
    for ch in text:
        if current and draw.textlength(current+ch,font=face)>width:
            lines.append(current);current=''
        current+=ch
    if current: lines.append(current)
    assert ''.join(lines)==text
    return lines

def layout(text):
    if re.search(r'…|⋯|\.{3}',text):
        raise ValueError('Digest contains ellipsis; correct the source before delivery')
    if len(re.findall(r'^###?\s+\d+\.',text,re.M))<5:
        raise ValueError('At least five detailed opportunities required')
    blocks=[]; current=[]
    for line in text.splitlines():
        if not line.strip(): continue
        if line.startswith('### ') or line.startswith('## ') or line.startswith('- **') and ' — ' in line:
            if current: blocks.append(current)
            current=[]
        if line.startswith('- **') and ' — ' in line:
            title,body=line.split(' — ',1)
            current.extend([title,body])
        else:
            current.append(line)
    if current:blocks.append(current)
    scratch=ImageDraw.Draw(Image.new('RGB',(1,1)))
    columns=[250]*3; cards=[]; expected=[]; rendered=[]
    for block in blocks:
        paragraphs=[]; h=PAD
        for i,line in enumerate(block):
            value=plain(line)
            if not value:continue
            is_title=i==0
            size=34 if is_title else 28
            face=ImageFont.truetype(FONT,size)
            lines=wrap(value,face,COL-2*PAD,scratch)
            expected.append(value);rendered.append(''.join(lines))
            paragraphs.append((h,lines,size,is_title))
            h+=len(lines)*(size+13)+18
        h+=PAD-18
        c=min(range(3),key=lambda x:columns[x]);y=columns[c]
        cards.append((MARGIN+c*(COL+GAP),y,h,paragraphs));columns[c]+=h+GAP
    assert expected==rendered
    return cards,max(columns)+64,expected

def render(digest,out,day):
    text=digest.read_text();cards,height,expected=layout(text)
    image=Image.new('RGB',(WIDTH,height),BG);draw=ImageDraw.Draw(image)
    draw.rectangle((0,0,WIDTH,196),fill=INK)
    draw.text((MARGIN,48),'抱怨雷达',font=ImageFont.truetype(FONT,68),fill='white')
    draw.text((MARGIN+370,72),day+'  /  过去24小时',font=ImageFont.truetype(FONT,34),fill='#a5e1da')
    draw.text((WIDTH-720,82),'产品机会 · 行动验证 · 证据与风险',font=ImageFont.truetype(FONT,28),fill='white')
    checked=0
    for x,y,h,paragraphs in cards:
        draw.rounded_rectangle((x,y,x+COL,y+h),radius=20,fill=CARD)
        draw.rounded_rectangle((x,y,x+COL,y+7),radius=3,fill=ACCENT)
        for offset,lines,size,title in paragraphs:
            face=ImageFont.truetype(FONT,size)
            for j,line in enumerate(lines):
                py=y+offset+j*(size+13)
                box=draw.textbbox((x+PAD,py),line,font=face)
                assert box[2]<=x+COL-PAD+1 and box[3]<y+h and box[3]<height
                draw.text((x+PAD,py),line,font=face,fill=ACCENT if title else INK)
                checked+=1
    out.parent.mkdir(parents=True,exist_ok=True)
    temp=out.with_suffix('.tmp.png');image.save(temp,optimize=True);os.replace(temp,out)
    with Image.open(out) as check:check.verify()
    if out.stat().st_size>10*1024*1024:raise ValueError('Image exceeds upload budget')
    report={'passed':True,'digest_sha256':hashlib.sha256(text.encode()).hexdigest(),'image_sha256':hashlib.sha256(out.read_bytes()).hexdigest(),'dimensions':[WIDTH,height],'cards':len(cards),'paragraphs':len(expected),'lines':checked,'text_complete':True,'bounds_checked':True,'ellipsis':False}
    report_dir=Path(__file__).resolve().parents[1]/'logs/layout-qa';report_dir.mkdir(parents=True,exist_ok=True)
    (report_dir/(day+'.json')).write_text(json.dumps(report,indent=2))
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--digest',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--date',required=True);a=p.parse_args()
    render(a.digest,a.out,a.date);print(a.out)
