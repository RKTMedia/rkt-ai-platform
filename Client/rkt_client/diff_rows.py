"""Align unified Git hunks without altering the patch used for mutations."""
import re

def align(patch):
    out=[];old=new=0;left=[];right=[];in_hunk=False
    def flush():
        for i in range(max(len(left),len(right))):
            a=left[i] if i<len(left) else ('','');b=right[i] if i<len(right) else ('','')
            out.append((*a,*b,'change'))
        left.clear();right.clear()
    for line in patch.splitlines():
        m=re.match(r'^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@',line)
        if m:
            flush();old,new=map(int,m.groups());in_hunk=True;out.append(('',line,'',line,'header'));continue
        if not in_hunk:out.append(('',line,'',line,'header'));continue
        if line.startswith('-'):left.append((str(old),line[1:]));old+=1
        elif line.startswith('+'):right.append((str(new),line[1:]));new+=1
        elif line.startswith(' '):flush();out.append((str(old),line[1:],str(new),line[1:],'context'));old+=1;new+=1
        else:flush();out.append(('',line,'',line,'header'))
    flush();return out
