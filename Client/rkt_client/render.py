"""Safe CommonMark/GFM subset rendered to Tk text tags; no HTML/remote fetch."""
from functools import lru_cache
import html

def code_block_html(code,language,palette,label='',index=None):
    body=html.escape(code)
    if language!='text':
        try:
            from pygments import highlight
            from pygments.formatters import HtmlFormatter
            from pygments.lexers import get_lexer_by_name
            style='friendly' if palette['window']=='#ffffff' else 'github-dark'
            body=highlight(code,get_lexer_by_name(language),HtmlFormatter(nowrap=True,noclasses=True,style=style))
        except Exception:pass
    heading=html.escape(label or language)
    if index is not None:heading+=f' · <a href="rktcopy:{index}">Копировать</a>'
    return (f'<p style="color:{palette["muted"]};font-size:9pt">{heading}</p>'
            f'<pre style="background:{palette["code"]};white-space:pre-wrap;'
            f'padding:10px;font-family:Consolas">{body}</pre>')

@lru_cache(maxsize=1)
def parser():
    from markdown_it import MarkdownIt
    return MarkdownIt('commonmark',{'html':False,'linkify':False}).enable('table').enable('strikethrough')

def highlighted(code,language):
    try:
        from pygments import lex
        from pygments.lexers import get_lexer_by_name
        from pygments.token import Keyword, String, Comment, Number
        lexer=get_lexer_by_name(language or 'text',stripnl=False,ensurenl=False)
        for token,value in lex(code,lexer):
            yield value,'syntax_keyword' if token in Keyword else 'syntax_string' if token in String else 'syntax_comment' if token in Comment else 'syntax_number' if token in Number else 'code'
    except Exception:yield code,'code'

def markdown_tokens(text):
    tokens=parser().parse(str(text));stack=[];lists=[];block='body';cells=False;quote=0
    for token in tokens:
        t=token.type
        if t=='heading_open':block='heading'
        elif t=='heading_close':yield '\n','heading';block='body'
        elif t=='blockquote_open':quote+=1
        elif t=='blockquote_close':quote=max(0,quote-1)
        elif t in ('bullet_list_open','ordered_list_open'):lists.append(None if t.startswith('bullet') else int(token.attrGet('start') or 1))
        elif t in ('bullet_list_close','ordered_list_close'):lists.pop()
        elif t=='list_item_open':
            n=lists[-1] if lists else None;yield '  '*len(lists)+('• ' if n is None else str(n)+'. '),'body'
            if n is not None:lists[-1]=n+1
        elif t=='paragraph_open' and quote:yield '│ '*quote,'quote'
        elif t=='paragraph_close':yield '\n','body'
        elif t=='table_open':cells=True
        elif t=='table_close':cells=False;yield '\n','body'
        elif t in ('td_close','th_close'):yield '  │  ','code'
        elif t=='tr_close':yield '\n','code'
        elif t=='hr':yield '────────────────────────\n','muted'
        elif t in ('fence','code_block'):
            yield from highlighted(token.content,token.info.split()[0] if token.info.strip() else '')
            yield '\n','code'
        elif t=='inline':
            for child in token.children or []:
                c=child.type
                if c in ('strong_open','em_open','s_open','link_open'):stack.append({'strong_open':'bold','em_open':'italic','s_open':'strike','link_open':'link'}[c])
                elif c in ('strong_close','em_close','s_close','link_close'):
                    if stack:stack.pop()
                elif c in ('softbreak','hardbreak'):yield '\n','body'
                elif c=='code_inline':yield child.content,'code'
                elif c=='image':yield '[Изображение: '+child.content+']','muted'
                elif c in ('text','html_inline'):
                    yield child.content,stack[-1] if stack else 'code' if cells else 'quote' if quote else block
                else:
                    if child.content:yield child.content,block
