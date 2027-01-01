"""Native policy forms; no JSON required except optional structured arguments."""
import json
from copy import deepcopy
from PySide6 import QtWidgets as W

def edit_item(parent,title,fields):
    d=W.QDialog(parent);d.setWindowTitle(title);layout=W.QFormLayout(d);widgets={}
    for key,label,value,choices in fields:
        if isinstance(choices,tuple):
            w=W.QListWidget();w.setSelectionMode(W.QAbstractItemView.SelectionMode.MultiSelection);w.setMaximumHeight(110)
            for option in dict.fromkeys([*choices,*csv(value)]):
                item=W.QListWidgetItem(option,w);item.setSelected(option in csv(value))
        elif choices:
            w=W.QComboBox();w.addItems(choices);w.setCurrentText(value)
        else:w=W.QLineEdit(value)
        layout.addRow(label,w);widgets[key]=w
    buttons=W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel);layout.addRow(buttons);buttons.accepted.connect(d.accept);buttons.rejected.connect(d.reject)
    if d.exec():return {k:w.currentText() if isinstance(w,W.QComboBox) else ",".join(i.text() for i in w.selectedItems()) if isinstance(w,W.QListWidget) else w.text() for k,w in widgets.items()}

def csv(s):return list(dict.fromkeys(x.strip() for x in s.split(',') if x.strip()))

def show(parent,bundle,validate,save,client=False):
    data=deepcopy(bundle);d=W.QDialog(parent);d.setWindowTitle('Permission Engine · конструктор полномочий');d.resize(950,650);layout=W.QVBoxLayout(d);tabs=W.QTabWidget();layout.addWidget(tabs);status=W.QLabel();status.setWordWrap(True);layout.addWidget(status)
    def safe(fn):
        try:fn();status.clear()
        except Exception as e:status.setText(str(e))
    def page(name):
        w=W.QWidget();l=W.QVBoxLayout(w);tabs.addTab(w,name);return l
    def button(l,name,fn):
        b=W.QPushButton(name);l.addWidget(b);b.clicked.connect(lambda:safe(fn));return b
    for key,title in [('groups','Группы ресурсов'),('profiles','Профили полномочий')]:
        l=page(title);lst=W.QListWidget();l.addWidget(lst)
        def refresh(key=key,lst=lst):
            lst.clear();lst.addItems(sorted(data['catalog'][key]))
        def edit(new,key=key,lst=lst,refresh=refresh,title=title):
            old=lst.currentItem().text() if not new and lst.currentItem() else '';mapping=data['catalog'][key];v=mapping.get(old,[] if key=='groups' else 'confirm')
            r=edit_item(d,title,[('id','ID',old,None),('value','Хосты через запятую' if key=='groups' else 'Базовый режим',','.join(v) if key=='groups' else v,None if key=='groups' else ['confirm','workspace','readonly','full'])])
            if r:
                if old and old!=r['id']:raise ValueError('ID существующей записи неизменяем')
                if new and r['id'] in mapping:raise ValueError('ID уже существует')
                mapping[r['id']]=csv(r['value']) if key=='groups' else r['value'];refresh()
        def delete(key=key,lst=lst,refresh=refresh):
            if lst.currentItem():data['catalog'][key].pop(lst.currentItem().text());refresh()
        button(l,'Добавить',lambda edit=edit:edit(True));button(l,'Редактировать',lambda edit=edit:edit(False));button(l,'Удалить',delete);refresh()
    l=page('Области и правила');scopes=W.QComboBox();l.addWidget(scopes);rules=W.QListWidget();l.addWidget(rules)
    def scope():return data['scopes'][scopes.currentIndex()]
    def refresh_rules():
        rules.clear()
        if scopes.currentIndex()>=0:rules.addItems([r['id']+' · '+r['effect'] for r in scope()['rules']])
    def refresh_scopes():
        scopes.clear();scopes.addItems([s['owner']+' · '+s['project'] for s in data['scopes']]);refresh_rules()
    scopes.currentIndexChanged.connect(refresh_rules)
    def edit_scope(new=False):
        s={'owner':'','project':'','rules':[]} if new else scope()
        r=edit_item(d,'Область полномочий',[('owner','ID владельца',s['owner'],None),('project','Проект',s['project'],None),('profiles','Назначенные профили (ID через запятую)',','.join(s.get('authority_profiles',[])),tuple(data['catalog']['profiles']))])
        if r:
            if client and (r['owner']!=s['owner'] or r['project']!=s['project']):raise ValueError('Область клиента фиксирована')
            s.update(owner=r['owner'],project=r['project'],authority_profiles=csv(r['profiles']))
            if new:data['scopes'].append(s)
            refresh_scopes()
    if not client:button(l,'Добавить область',lambda:edit_scope(True))
    button(l,'Назначить профили / изменить область',edit_scope)
    def edit_rule(new):
        s=scope();i=rules.currentRow();old={} if new else s['rules'][i] if i>=0 else None
        if old is None:return
        fields=[('id','ID',old.get('id',''),None),('effect','Действие',old.get('effect','delegate'),['delegate','allow','deny','ask'])]
        for k in ('profiles','tools','categories','resources','group_ids'):
            singular={'tools':'tool','categories':'category','resources':'resource'}.get(k);v=old.get(k,[]);v=([old[singular]] if not v or old[singular] in v else v) if singular in old else v
            if singular in old and old.get(k) and old[singular] not in old[k]:raise ValueError('Несовместимые старые селекторы; исправьте JSON')
            choices={'profiles':tuple(['readonly','workspace','confirm','full',*data['catalog']['profiles']]),'group_ids':tuple(data['catalog']['groups']),'categories':tuple(['remote','shell','file','network','registered script'])}.get(k)
            fields.append((k,k+' (ID через запятую)',','.join(v),choices))
        fields.extend([('mode','Аргументы',old.get('argument_match',{}).get('mode','exact' if 'arguments' in old else 'any'),['any','partial','pattern','exact']),('arguments','Аргументы JSON',json.dumps(old.get('arguments',{}),ensure_ascii=False),None)])
        r=edit_item(d,'Правило',fields)
        if r:
            rule={'id':r['id'],'effect':r['effect'],'argument_match':{'mode':r['mode']}}
            for k in ('profiles','tools','categories','resources','group_ids'):
                if csv(r[k]):rule[k]=csv(r[k])
            if old.get('resource_groups'):rule['resource_groups']=old['resource_groups']
            if r['mode']!='any':rule['arguments']=json.loads(r['arguments'])
            if new:s['rules'].append(rule)
            else:s['rules'][i]=rule
            refresh_rules()
    button(l,'Добавить правило',lambda:edit_rule(True));button(l,'Изменить правило',lambda:edit_rule(False))
    def delete_rule():
        if rules.currentRow()>=0:scope()['rules'].pop(rules.currentRow());refresh_rules()
    button(l,'Удалить правило',delete_rule);refresh_scopes()
    def submit():validate(data);save(data);d.accept()
    button(layout,'Сохранить',submit);button(layout,'Отмена',d.reject);return d.exec()
