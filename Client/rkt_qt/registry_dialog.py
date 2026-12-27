"""Typed native registry forms for local client or server operator."""
import json
from pathlib import Path
from PySide6 import QtCore as C,QtWidgets as W
from . import registry as R

def show(parent,path,owner=None,root=None,locked=False):
    path=Path(path);w=W.QDialog(parent);w.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose);w.setWindowTitle('Профессиональные инструменты');w.resize(900,690);l=W.QVBoxLayout(w);l.addWidget(W.QLabel(str(path)));info=W.QLabel();info.setWordWrap(True);l.addWidget(info);data,digest=R.load(path);rev=[digest];projects=W.QComboBox();projects.setObjectName('registry-projects');l.addWidget(projects);bar=W.QHBoxLayout();l.addLayout(bar);o=W.QLineEdit(owner or '');p=W.QLineEdit(str(root or ''));o.setObjectName('registry-owner');p.setObjectName('registry-root');o.setReadOnly(locked);p.setReadOnly(locked);o.setPlaceholderText('ID пространства / устройства');p.setPlaceholderText('Корень проекта');bar.addWidget(o);bar.addWidget(p);tabs=W.QTabWidget();tabs.setObjectName('registry-tabs');l.addWidget(tabs,1);groups={}
    def message(e):info.setText(str(e))
    def btn(layout,label,fn):b=W.QPushButton(label);b.clicked.connect(lambda _:fn());layout.addWidget(b);return b
    def list_projects():
        projects.clear()
        for i,x in enumerate(data['projects']):
            if locked and (x.get('owner')!=owner or Path(x.get('root','')).resolve()!=Path(root).resolve()):continue
            projects.addItem(str(x['owner'])+' · '+str(x['root']),i)
    def current():
        i=projects.currentData();return data['projects'][i] if i is not None else None
    def new_project():
        try:
            r=Path(p.text()).resolve(strict=True);ident=o.text().strip()
            if not ident or not r.is_dir() or path.resolve().is_relative_to(r):raise ValueError('Укажите владельца и конкретный корень вне реестра')
            idx=next((i for i,x in enumerate(data['projects']) if x.get('owner')==ident and Path(x.get('root','')).resolve()==r),None)
            if idx is None:data['projects'].append({'owner':ident,'root':str(r)});idx=len(data['projects'])-1
            list_projects();projects.setCurrentIndex(projects.findData(idx))
        except Exception as e:message(e)
    project_button=btn(bar,'Добавить / выбрать',new_project);project_button.setObjectName('registry-add-project')
    def reload_groups():
        pr=current()
        for group,(lst,name,fields) in groups.items():
            lst.clear();entries=(pr or {}).get(group,{})
            if group=='computer':lst.addItem('computer')
            else:lst.addItems(sorted(entries));
            if lst.count():lst.setCurrentRow(0)
            else:load_group(group,None)
    def load_group(group,key):
        pr=current() or {};lst,name,fields=groups[group];name.setText(key or ('computer' if group=='computer' else ''));spec=pr.get(group,{}) if group=='computer' else pr.get(group,{}).get(key,{})
        for k,(typ,widget) in fields.items():
            v=spec.get(k,False if typ=='bool' else [] if typ=='list' else '')
            if typ=='bool':widget.setChecked(bool(v))
            elif typ=='list':widget.setPlainText(json.dumps(v,ensure_ascii=False))
            else:widget.setText(str(v))
    def commit(group):
        try:
            pr=current()
            if pr is None:raise ValueError('Выберите проект')
            lst,name,fields=groups[group];key=name.text().strip();values={k:(x.isChecked() if typ=='bool' else x.toPlainText() if typ=='list' else x.text()) for k,(typ,x) in fields.items()};R.edit(pr,group,key,values);reload_groups();items=lst.findItems(key,C.Qt.MatchFlag.MatchExactly)
            if items:lst.setCurrentItem(items[0])
            message('Изменение подготовлено. Нажмите «Сохранить реестр».')
        except Exception as e:message(e)
    def remove(group):
        pr=current();lst,name,_=groups[group]
        if not pr or group=='computer' or not lst.currentItem():return
        key=lst.currentItem().text();pr.get(group,{}).pop(key,None);reload_groups();message('Запись удалена из подготовленной конфигурации.')
    for group,defs in R.FIELDS.items():
        page=W.QWidget();box=W.QHBoxLayout(page);left=W.QVBoxLayout();box.addLayout(left,1);lst=W.QListWidget();left.addWidget(lst,1);right=W.QVBoxLayout();box.addLayout(right,3);form=W.QFormLayout();right.addLayout(form);name=W.QLineEdit();name.setObjectName('registry-name-'+group);name.setReadOnly(group=='computer');form.addRow('Имя',name);fields={}
        for k,typ in defs.items():
            x=W.QCheckBox() if typ=='bool' else W.QPlainTextEdit() if typ=='list' else W.QLineEdit()
            if typ=='list':x.setMaximumHeight(65);x.setPlaceholderText('["значение"]')
            x.setObjectName('registry-'+group+'-'+k);form.addRow(k,x);fields[k]=(typ,x)
        groups[group]=(lst,name,fields);lst.currentTextChanged.connect(lambda key,g=group:load_group(g,key));new_button=btn(left,'Новая запись',lambda g=group:load_group(g,None));new_button.setObjectName('registry-new-'+group);remove_button=btn(left,'Удалить',lambda g=group:remove(g));remove_button.setObjectName('registry-remove-'+group);apply_button=btn(right,'Применить поля',lambda g=group:commit(g));apply_button.setObjectName('registry-apply-'+group);right.addStretch();tabs.addTab(page,group.upper())
    def save():
        try:rev[0]=R.save(path,data,rev[0]);message('Реестр сохранён. Зарегистрированные инструменты применяются согласно текущим полномочиям.')
        except Exception as e:message(e)
    projects.currentIndexChanged.connect(lambda _:reload_groups());save_button=btn(l,'Сохранить реестр',save);save_button.setObjectName('registry-save');list_projects()
    if locked and projects.count()==0:new_project()
    reload_groups();w.show();return w
