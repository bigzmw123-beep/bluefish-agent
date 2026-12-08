"""Build the reader-facing Chinese brief/PRD using the bundled document runtime."""
from pathlib import Path
import argparse,re
from docx import Document
from docx.shared import Inches,Pt,RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT

REPOSITORY='https://github.com/bigzmw123-beep/bluefish-agent/blob/main/docs/'
def font(style,size,bold=False):
    style.font.name='Times New Roman';style.font.size=Pt(size);style.font.bold=bold;style.font.color.rgb=RGBColor(0,0,0)
    rpr=style.element.get_or_add_rPr();fonts=rpr.find(qn('w:rFonts'))
    if fonts is None:fonts=OxmlElement('w:rFonts');rpr.insert(0,fonts)
    for a in ('ascii','hAnsi','cs'):fonts.set(qn('w:'+a),'Times New Roman')
    fonts.set(qn('w:eastAsia'),'宋体')
    for a in ('asciiTheme','hAnsiTheme','eastAsiaTheme','cstheme'):
        if fonts.get(qn('w:'+a)):del fonts.attrib[qn('w:'+a)]

def inline(paragraph,text):
    parts=re.split(r'(\[[^\]]+\]\([^)]+\)|\*\*[^*]+\*\*|`[^`]+`)',text)
    for part in parts:
        match=re.fullmatch(r'\[([^\]]+)\]\(([^)]+)\)',part)
        if match:
            label,url=match.groups();url=url if url.startswith('http') else REPOSITORY+url
            rel=paragraph.part.relate_to(url,RT.HYPERLINK,is_external=True);link=OxmlElement('w:hyperlink');link.set(qn('r:id'),rel)
            run=OxmlElement('w:r');props=OxmlElement('w:rPr');color=OxmlElement('w:color');color.set(qn('w:val'),'17365D');props.append(color);run.append(props);value=OxmlElement('w:t');value.text=label;run.append(value);link.append(run);paragraph._p.append(link)
        else:
            run=paragraph.add_run(part[2:-2] if part.startswith('**') else part[1:-1] if part.startswith('`') else part)
            if part.startswith('**'):run.bold=True

def table(document,rows):
    n=len(rows[0]);tbl=document.add_table(rows=1,cols=n);tbl.autofit=False
    widths=([1.4,2.1,3.0] if n==3 else [1.55,4.95] if n==2 else [6.5/n]*n)
    for i,w in enumerate(widths):tbl.columns[i].width=Inches(w)
    for ridx,row in enumerate(rows):
        cells=tbl.rows[0].cells if ridx==0 else tbl.add_row().cells
        for i,value in enumerate(row):
            cells[i].width=Inches(widths[i]);p=cells[i].paragraphs[0];p.paragraph_format.space_after=Pt(4);p.paragraph_format.space_before=Pt(4);p.paragraph_format.line_spacing=1.05;inline(p,value)
            for run in p.runs:run.font.size=Pt(10.5);run.bold=ridx==0 or run.bold
            tcpr=cells[i]._tc.get_or_add_tcPr();margins=OxmlElement('w:tcMar')
            for side in ('top','left','bottom','right'):
                child=OxmlElement('w:'+side);child.set(qn('w:w'),'70');child.set(qn('w:type'),'dxa');margins.append(child)
            tcpr.append(margins)
            if ridx==0:
                shade=OxmlElement('w:shd');shade.set(qn('w:fill'),'E7EDF5');tcpr.append(shade)
        trpr=tbl.rows[ridx]._tr.get_or_add_trPr();trpr.append(OxmlElement('w:cantSplit'))
        if ridx==0:
            trpr.append(OxmlElement('w:tblHeader'))
            for cell in cells:cell.paragraphs[0].paragraph_format.keep_with_next=True
    borders=OxmlElement('w:tblBorders')
    for side in ('top','left','bottom','right','insideH','insideV'):
        edge=OxmlElement('w:'+side);edge.set(qn('w:val'),'single');edge.set(qn('w:sz'),'4');edge.set(qn('w:color'),'D9D9D9');borders.append(edge)
    tbl._tbl.tblPr.append(borders);document.add_paragraph().paragraph_format.space_after=Pt(0)

def markdown(document,text):
    lines=text.splitlines();i=0
    while i<len(lines):
        line=lines[i].strip()
        if not line:i+=1;continue
        if line.startswith('|'):
            rows=[]
            while i<len(lines) and lines[i].strip().startswith('|'):
                row=[v.strip() for v in lines[i].strip().strip('|').split('|')]
                if not all(re.fullmatch(r':?-+:?',v.replace(' ','')) for v in row):rows.append(row)
                i+=1
            table(document,rows);continue
        if line.startswith('```'):
            mode=line[3:];block=[];i+=1
            while i<len(lines) and not lines[i].startswith('```'):block.append(lines[i]);i+=1
            if mode=='mermaid':block=['管理员 QQ → 身份校验 → 持久队列 → DSH → 文件核验 → QQ 回传 → 记忆摘要']
            for value in block:
                p=document.add_paragraph();p.paragraph_format.left_indent=Inches(.15);p.paragraph_format.space_after=Pt(3);r=p.add_run(value);r.font.size=Pt(10.5)
            i+=1;continue
        if line.startswith('# '):document.add_heading(line[2:],level=1)
        elif line.startswith('## '):document.add_heading(line[3:],level=1)
        elif line.startswith('### '):document.add_heading(line[4:],level=2)
        elif re.match(r'^\d+\. ',line):p=document.add_paragraph(style='List Number');inline(p,re.sub(r'^\d+\. ','',line))
        elif line.startswith('- '):p=document.add_paragraph(style='List Bullet');inline(p,line[2:])
        else:p=document.add_paragraph();inline(p,line)
        i+=1

def build(repository,target):
    repo=Path(repository);doc=Document();section=doc.sections[0];section.page_width=Inches(8.5);section.page_height=Inches(11)
    section.top_margin=section.bottom_margin=section.left_margin=section.right_margin=Inches(1)
    for name,size,bold in [('Normal',12,False),('Title',18,True),('Subtitle',12,False),('Heading 1',15,True),('Heading 2',13,True),('List Bullet',12,False),('List Number',12,False),('Header',10,False),('Footer',10,False)]:font(doc.styles[name],size,bold)
    for name in ('Normal','List Bullet','List Number'):
        p=doc.styles[name].paragraph_format;p.space_before=Pt(0);p.space_after=Pt(6);p.line_spacing=1.1
    for name in ('Heading 1','Heading 2'):
        p=doc.styles[name].paragraph_format;p.space_before=Pt(12);p.space_after=Pt(6);p.keep_with_next=True
    for border in doc.styles['Title'].element.xpath('./w:pPr/w:pBdr/w:bottom'):border.set(qn('w:val'),'nil')
    doc.add_paragraph('蓝色大肥鱼项目说明',style='Title');doc.add_paragraph('个人助理 Agent 补充 PRD',style='Subtitle');doc.add_paragraph('版本 v0.4　更新日期 2026年12月6日')
    doc.add_heading('先用一分钟了解',level=1)
    doc.add_paragraph('这是一个以 QQ 为入口、以本机电脑为执行端、具备持久记忆的个人助理。肥鱼负责与你交流、接任务和回传结果，DSH 负责独立目录中的电脑工作。')
    table(doc,[['你要做什么','从哪里开始'],['聊天与社交','沿用 QQ 私聊、受配置限制的群聊和空间功能'],['交办电脑任务','QQ 发 /任务 加具体要求，或打开桌面“电脑任务”页'],['查看与停止','/任务列表、/任务状态 编号、/取消任务 编号'],['获取结果','QQ 文字与附件，以及桌面任务页下载'],['了解实现','阅读后面的架构、状态、数据和验收要求']])
    doc.add_paragraph('本期先做好文件、文档和代码任务闭环。它尚不等于能点击任意桌面软件的全能助手，也不会默认覆盖原项目或自动发布。任务完成、文件生成和 QQ 送达分别记账。')
    doc.add_heading('马上试用',level=2)
    p=doc.add_paragraph();p.add_run('/任务 生成一份三天学习计划，保存为Markdown文件').bold=True
    doc.add_paragraph('先启动桌面控制中心和肥鱼，确认 QQ 小号已登录，再由管理员大号私聊交办。电脑需保持在线；任务在后台处理。')
    doc.add_paragraph('真实对话的 54 道脱敏草稿仍需人工复核。旧合成题曾有歧义，历史高分不能写成生产准确率。')
    doc.add_page_break()
    prd=(repo/'docs/PRD.zh-CN.md').read_text('utf-8').splitlines();markdown(doc,'\n'.join(prd[1:]))
    footer=section.footer.paragraphs[0];footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=footer.add_run('蓝色大肥鱼 v0.4　');r.font.size=Pt(10)
    field=OxmlElement('w:fldSimple');field.set(qn('w:instr'),'PAGE');footer._p.append(field)
    doc.core_properties.title='蓝色大肥鱼项目说明与补充PRD';doc.core_properties.subject='个人助理Agent产品与实现边界';doc.core_properties.author='BlueFish Agent';doc.core_properties.keywords='Agent, QQ, DSH, PRD, RAG'
    target=Path(target);target.parent.mkdir(parents=True,exist_ok=True);doc.save(target);print(target)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--repository',required=True);p.add_argument('--output',required=True);args=p.parse_args();build(args.repository,args.output)
