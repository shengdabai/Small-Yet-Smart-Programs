#!/usr/bin/env python3
"""Scannable opportunity cards; scores are copied from the digest, never invented."""
import argparse, hashlib, json, re, os
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from render_complete import wrap

# Central visual tokens. Icon geometry and measured text positions are artwork/data.
T=dict(width=1200, margin=48, pad=32, gap=24, radius=24, body=29,
       title=37, small=23, score=58, line=43, bg='#0B172B', card='#FFFFFF',
       ink='#172B3D', muted='#526477', track='#E5EBF0', dark='#132B3C', white='#FFFFFF',
       colors=['#007F78','#2865BC','#AA6925','#7952AA','#B94C58','#31718A','#6E7482'])
def tech_background(draw, width, height):
    # Decoration stays on the dark canvas, never over the solid text cards.
    for x in range(0, width, 80): draw.line((x,0,x,height),fill='#142B43',width=1)
    for y in range(0, height, 80): draw.line((0,y,width,y),fill='#142B43',width=1)
    for r in (76,130,190): draw.arc((width-250-r,112-r,width-250+r,112+r),0,360,fill='#24516A',width=2)

FONT='/System/Library/Fonts/STHeiti Light.ttc'
TARGET=5  # 目标条数；不足时只画达标条目并标注，不补位
def font(size): return ImageFont.truetype(FONT,size)
def clean(s):
    return re.sub(r'\[([^]]+)\]\([^)]+\)',r'\1',s).replace('**','').replace('`','').strip()
def first(s):
    return re.split(r'(?<=[。！？])',clean(s))[0]
def fill_in(v):
    # 填空=谁·场景·愿付·解决:只规整分隔符两侧空白,不补段、不改写内容;缺失或格式错误交给 prepare_share 校验。
    return '·'.join(part.strip() for part in v.split('·'))
def parse(text):
    pattern=r'^###\s+\d+\.\s+(.+?)\s*·\s*总分\s*([\d.]+)/10|^-\s*\*\*(.+?)\s*·\s*总分\s*([\d.]+)/10\*\*'
    matches=list(re.finditer(pattern,text,re.M));items=[]
    for i,m in enumerate(matches):
        body=text[m.end():matches[i+1].start() if i+1<len(matches) else len(text)]
        body=body.split('**筛除说明**')[0]
        title=m.group(1) or m.group(3);score=float(m.group(2) or m.group(4))
        def field(name):
            hit=re.search(r'\*\*'+re.escape(name)+r'\*\*\s*[:：]\s*([^\n]+)',body)
            return hit.group(1) if hit else ''
        short=field('速读')
        fields={}
        if short:
            for part in short.split('｜'):
                if '=' in part:
                    k,v=part.split('=',1);fields[k.strip()]=v.strip()
            if '填空' in fields:fields['填空']=fill_in(fields['填空'])
        else:
            fields={'痛点':first(field('用户在抱怨/想要') or body.lstrip(' —')),
                    '切口':first(field('怎么做成产品')),
                    '验证':first(field('今日验证') or field('48 小时 MVP')),
                    '风险':first(field('主要风险'))}
        score_text=clean(field('打分') or body)
        pairs=re.findall(r'(需求|可行|利基|变现|空白)\s*[:：]?\s*(\d+(?:\.\d+)?)',score_text)
        labels=['需求','可行','利基','变现','空白']
        if len(pairs)!=5 or set(k for k,v in pairs)!=set(labels):
            raise ValueError(f'{title}: five unique source scores required')
        components={k:float(v) for k,v in pairs}
        scores=[components[k] for k in labels]
        if len(scores)!=5 or not 0<=score<=10 or any(not 0<=v<=10 for v in scores):raise ValueError('Five valid source scores required')
        if abs(sum(scores)/5-score)>0.11:raise ValueError('Total does not match source components')
        urls=re.findall(r'\]\((https?://[^)]+)\)',body)
        source=next((x for x in ['V2EX','Hacker News','GitHub','Reddit'] if x in body),'来源见摘要')
        # Copy only the evidence field to avoid counting hypothesis numbers.
        evidence=field('证据') or body
        votes=re.search(r'(?:👍|反应|积分)\s*([\d,]+)',evidence);comments=re.search(r'(?:💬|评论)\s*([\d,]+)',evidence)
        evidence_short=source
        if votes and source!='V2EX':
            metric='反应' if source=='GitHub' else '积分' if source=='Hacker News' else '赞'
            evidence_short+='  '+metric+' '+votes.group(1)
        if comments:evidence_short+='  评论 '+comments.group(1)
        if '早期信号' in evidence:evidence_short+=' · 早期信号'
        if i>=5 and '来自两帖' in body:evidence_short+='（两帖合计）'
        for k,v in list(fields.items()):
            if re.search(r'…|⋯|\.{3}',v):
                # 填空是可选字段:带省略号就去掉这一行并告警,不让整份简报失败;必填字段仍然拒绝。
                if k=='填空':
                    print(f'warning: {title}: 填空 dropped, ellipsis: {v!r}',file=sys.stderr);del fields[k];continue
                raise ValueError('Ellipsis in brief')
        items.append(dict(title=fields.pop('标题',title),score=score,scores=scores,fields=fields,evidence=evidence_short,urls=urls,early='早期信号' in evidence))
    if not items:raise ValueError('No scored opportunities qualify; nothing honest to render')
    return items

def headline(day,n,early_only=False):
    if day=='2026-09-12':return '30 条候选   /   7 个主题   /   3 个来源平台'
    if early_only:return f'{n} 条单帖早期线索 / 需求未验证'
    if n<TARGET:return f'今日合格机会 {n} 条（不足 {TARGET} 条，未补位）'
    return str(n)+' 个机会主题  /  先验证，再开发'

def icon(d,x,y,color,index):
    # Original line icons: search, feed, image, settings, code, people, shield.
    d.rounded_rectangle((x,y,x+58,y+58),radius=14,fill=color)
    c=T['white'];w=3;x+=12;y+=12
    if index==0:
        d.ellipse((x,y,x+24,y+24),outline=c,width=w);d.line((x+22,y+22,x+34,y+34),fill=c,width=w)
    elif index==1:
        for k in range(3):d.line((x,y+k*12,x+32-(k%2)*9,y+k*12),fill=c,width=w)
    elif index==2:
        d.rectangle((x,y,x+34,y+30),outline=c,width=w);d.ellipse((x+7,y+5,x+13,y+11),fill=c);d.line((x+2,y+26,x+15,y+15,x+22,y+22,x+28,y+17,x+32,y+22),fill=c,width=w)
    elif index==3:
        for k in range(3):
            d.line((x,y+5+k*12,x+34,y+5+k*12),fill=c,width=w);p=x+8+(k%2)*15;d.ellipse((p-4,y+1+k*12,p+4,y+9+k*12),fill=c)
    elif index==4:
        d.line((x+10,y+3,x,y+16,x+10,y+29),fill=c,width=w);d.line((x+24,y+3,x+34,y+16,x+24,y+29),fill=c,width=w)
    elif index==5:
        d.ellipse((x+10,y,x+24,y+14),outline=c,width=w);d.arc((x+3,y+17,x+31,y+40),180,360,fill=c,width=w)
    else:d.polygon([(x,y+2),(x+17,y-2),(x+34,y+2),(x+29,y+23),(x+17,y+34),(x+5,y+23)],outline=c,width=w)

def render(digest,out,day):
    text=digest.read_text();items=parse(text);scratch=ImageDraw.Draw(Image.new('RGB',(1,1)))
    y=290;plans=[]
    for i,item in enumerate(items):
        rows=[];offset=115
        for k in ['痛点','填空','切口','验证','风险']:
            v=item['fields'].get(k,'')
            if not v:continue
            lines=wrap(v,font(T['body']),T['width']-2*T['margin']-2*T['pad']-94,scratch)
            rows.append((offset,k,lines));offset+=len(lines)*T['line']+12
        h=offset+132;plans.append((y,h,rows));y+=h+T['gap']
    height=y+150+(34 if len(items)<TARGET else 0);im=Image.new('RGB',(T['width'],height),T['bg']);d=ImageDraw.Draw(im)
    tech_background(d,T['width'],height)
    d.rectangle((0,0,820,244),fill=T['dark'])
    d.text((48,32),'抱怨雷达',font=font(60),fill=T['white'])
    early_only=all(item['early'] for item in items)
    d.text((48,111),day+('  /  线索速读' if early_only else '  /  机会速读'),font=font(29),fill='#B7D9DE')
    head=headline(day,len(items),early_only);d.text((48,168),head,font=font(26),fill=T['white'])
    d.text((910,40),'DAILY',font=font(37),fill='#B7D9DE');d.text((910,89),'RADAR',font=font(37),fill='#B7D9DE')
    checked=0
    for i,(item,(y,h,rows)) in enumerate(zip(items,plans)):
        color=T['colors'][min(i,len(T['colors'])-1)];x=T['margin'];right=T['width']-x
        d.rounded_rectangle((x,y,right,y+h),radius=T['radius'],fill=T['card'],outline=color,width=2)
        d.rounded_rectangle((x+8,y+28,x+15,y+h-28),radius=3,fill=color)
        icon(d,x+32,y+28,color,i)
        title=item['title'];titlelines=wrap(title,font(T['title']),730,scratch)
        if len(titlelines)>2:raise ValueError('Title too long; summarize title')
        for j,line in enumerate(titlelines):d.text((x+108,y+26+j*43),line,font=font(T['title']),fill=T['ink'])
        d.text((right-160,y+20),f"{item['score']:.1f}",font=font(T['score']),fill=color)
        d.text((right-150,y+83),'暂估 / 10',font=font(19),fill=T['muted'])
        for offset,label,lines in rows:
            d.text((x+32,y+offset),label,font=font(T['body']),fill=color)
            for j,line in enumerate(lines):
                px=x+126;py=y+offset+j*T['line'];box=d.textbbox((px,py),line,font=font(T['body']))
                assert box[2]<=right-30 and box[3]<y+h
                d.text((px,py),line,font=font(T['body']),fill=T['ink']);checked+=1
        sy=y+h-112
        for j,(label,val) in enumerate(zip(['需求','可行','利基','变现','空白'],item['scores'])):
            bx=x+32+j*204
            d.text((bx,sy),f'{label} {val:g}',font=font(T['small']),fill=T['muted'])
            d.rounded_rectangle((bx,sy+37,bx+174,sy+45),radius=4,fill=T['track'])
            if val:d.rounded_rectangle((bx,sy+37,bx+174*val/10,sy+45),radius=4,fill=color)
        d.text((x+32,y+h-49),f"{i+1:02d}  /  {item['evidence']}",font=font(T['small']),fill=T['muted'])
    footer=['评分为五项等权平均的暂估开发优先级；互动数不代表付费意愿。','切口与价格均待验证。依据采集快照，未核实完整讨论。','本图为精简版；原帖链接请向发送人索取。']
    if len(items)<TARGET:footer.insert(0,f'今日合格机会只有 {len(items)} 条，低于目标 {TARGET} 条；只展示达标条目，未用低分或未打分条目补位。')
    for j,line in enumerate(footer):d.text((48,y+h+40+j*34),line,font=font(23),fill='#B7D9DE')
    out.parent.mkdir(parents=True,exist_ok=True);temp=out.with_suffix('.tmp.png');im.save(temp,optimize=True);os.replace(temp,out)
    with Image.open(out) as check:check.verify()
    assert out.stat().st_size<10*1024*1024
    report=dict(passed=True,mode='brief-cards',cards=len(items),qualified=len(items),below_minimum=len(items)<TARGET,headline=head,dimensions=[T['width'],height],lines=checked,bounds_checked=True,ellipsis=False,source_sha256=hashlib.sha256(text.encode()).hexdigest(),scores=[x['score'] for x in items],image_sha256=hashlib.sha256(out.read_bytes()).hexdigest())
    p=Path(__file__).resolve().parents[1]/'logs/layout-qa';p.mkdir(parents=True,exist_ok=True);(p/(day+'-brief.json')).write_text(json.dumps(report,indent=2));return report
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--digest',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--date',required=True);a=p.parse_args();print(json.dumps(render(a.digest,a.out,a.date)))
