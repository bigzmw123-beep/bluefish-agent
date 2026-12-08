"""The narrow Host command envelope for owner messages, not a second LLM planner."""
import re
PREFIX='/__bluefish_channel__ '
def original_message(message):
    text=message.get('processed_plain_text','')
    return {**message,'processed_plain_text':text[len(PREFIX):]} if isinstance(text,str) and text.startswith(PREFIX) else message
def message_kind(text):
    return 'task' if re.search(r'(生成|写(?:一|个|份|篇)|做(?:个|份|一)|修改|改成|整理|分析|制作|保存|运行|修复|实现|开发|处理).*(文件|报告|计划|脚本|代码|文档|csv|表格|pdf|docx|xlsx|markdown|\.md|日志|项目|游戏)',text,re.I|re.S) else 'chat'
