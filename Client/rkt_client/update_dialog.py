"""GitLab update discovery, verified download, and explicit in-place restart."""
from rkt_qt.language import text as _ui
from .api import user_error
import base64, json,subprocess,sys,time,tempfile,shutil
from pathlib import Path
from PySide6 import QtCore as C,QtWidgets as W
from shiboken6 import isValid
from .native_dialogs import dialog,button,text,status_text
from .dialog_ui import form_section, card, action_row
from . import settings,update
from .edition import CORPORATE,CHANNEL

class Updates:
    def start_updates(self):
        self._update_busy=False;self._release=None;self._update_key='';self._update_timer=C.QTimer(self.window);self._update_timer.setInterval(30*60*1000);self._update_timer.timeout.connect(self.check_background);self._update_timer.start();C.QTimer.singleShot(5000,self.check_background)
        result=settings.ROOT/'update-result.json'
        if result.exists():
            try:
                r=json.loads(result.read_text(encoding='utf-8'));self.inbox.add(_ui('Обновление'),_ui('Клиент обновлён') if r.get('applied') else _ui('Обновление не применено: ')+str(r.get('error') or r.get('conflicts','')),None);result.unlink()
            except Exception as e:self.status.set(user_error(e))
    def check_background(self):
        if CORPORATE:return
        if self._closed or self._update_busy or not self.settings.get('gitlab_release_background'):return
        origin=self.settings.get('gitlab_release_origin','');project=self.settings.get('gitlab_release_project','')
        if not origin or not project:return
        self._update_busy=True
        def work():return update.gitlab_release(origin,project,update.release_token(self.settings))
        def done(r):
            self._update_busy=False
            if (origin,project)!=(self.settings.get('gitlab_release_origin'),self.settings.get('gitlab_release_project')):return
            self._release=r
            if r['newer'] and r['archive'] and r['checksum'] and self.settings.get('last_release_notice')!=r['version']:
                self.inbox.add(_ui('Обновление'),_ui('Доступна версия ')+r['version']+_ui(' · Настройки → Обновить клиент'),None)
                self.notify_desktop(_ui('Доступно обновление ')+r['version'])
                self.settings['last_release_notice']=r['version'];self.save_settings()
        def fail(e):self._update_busy=False;self.status.set(_ui('Проверка обновлений: ')+str(e)[:150])
        self.async_call(work,done,fail,guard=False)
    def update_client(self):
        if CORPORATE:
            w,l=dialog(self,_ui('Обновление клиента'),(590,320))
            summary=card(l,CHANNEL)
            summary.addWidget(text(_ui('В пилотной сборке автоматическая установка отключена. Корпоративный выпуск должен поступать из подписанного канала.')))
            button(l,_ui('Закрыть'),w.close);w.show();return
        w,l=dialog(self,_ui('Обновление клиента'),(720,580));from . import __version__;summary=card(l,_ui('Установленная версия'));summary.addWidget(text(__version__));form=form_section(l,_ui('Источник GitLab'));origin=W.QLineEdit(self.settings.get('gitlab_release_origin',''));project=W.QLineEdit(self.settings.get('gitlab_release_project',''));token=W.QLineEdit();token.setEchoMode(W.QLineEdit.EchoMode.Password)
        try:token.setText(update.release_token(self.settings))
        except Exception:pass
        for name,field in [('GitLab HTTPS',origin),(_ui('Проект'),project),(_ui('Токен GitLab'),token)]:form.addRow(name,field)
        background=W.QCheckBox(_ui('Проверять новые версии в фоне (каждые 30 минут)'));background.setChecked(bool(self.settings.get('gitlab_release_background')));l.addWidget(background);remember=W.QCheckBox(_ui('Сохранить токен через DPAPI'));remember.setChecked(bool(self.settings.get('gitlab_release_token')));l.addWidget(remember);msg=status_text(_ui('Обновление не изменяет настройки и историю. Установка выполняется после закрытия клиента.'));l.addWidget(msg);r=[None];key=[''];row=action_row(l)
        def save_config():
            self.settings.update(gitlab_release_origin=origin.text().strip(),gitlab_release_project=project.text().strip(),gitlab_release_background=background.isChecked());self.settings.pop('gitlab_release_token',None)
            if remember.isChecked() and token.text():self.settings['gitlab_release_token']=base64.b64encode(settings.crypt(token.text().encode(),True)).decode()
            self.save_settings()
        def check():
            save_config();o=origin.text().strip();p=project.text().strip();key[0]=token.text();find.setEnabled(False);install.setEnabled(False);msg.setText(_ui('Проверка…'))
            def done(v):
                if not isValid(w):return
                r[0]=v;find.setEnabled(True);install.setEnabled(v['newer'] and bool(v['archive'] and v['checksum']));msg.setText(_ui('Доступна версия ')+v['version'] if v['newer'] else _ui('Установлена актуальная версия'))
            def fail(e):
                if isValid(w):find.setEnabled(True);msg.setText(user_error(e))
            self.async_call(lambda:update.gitlab_release(o,p,key[0]),done,fail,guard=False)
        def staged(work):
            find.setEnabled(False);install.setEnabled(False);local.setEnabled(False);msg.setText(_ui('Подготовка пакета и объединение локальных правок…'))
            def done(stage):
                if not isValid(w):shutil.rmtree(stage,ignore_errors=True);return
                if self.active:
                    shutil.rmtree(stage,ignore_errors=True);msg.setText(_ui('Появилось активное задание. Повторите после его завершения.'));find.setEnabled(True);install.setEnabled(bool(r[0]));local.setEnabled(True);return
                try:
                    subprocess.Popen([sys.executable,'-m','rkt_client.update_worker',str(stage)],cwd=Path(__file__).resolve().parents[1],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));w.close();self.close()
                except Exception as e:shutil.rmtree(stage,ignore_errors=True);msg.setText(user_error(e));find.setEnabled(True);install.setEnabled(bool(r[0]));local.setEnabled(True)
            def fail(e):
                if isValid(w):msg.setText(user_error(e));find.setEnabled(True);install.setEnabled(bool(r[0]));local.setEnabled(True)
            self.async_call(work,done,fail,guard=False)
        def apply():
            if self.active:return msg.setText(_ui('Завершите активные задания перед перезапуском'))
            if not r[0] or W.QMessageBox.question(w,_ui('Установить обновление'),_ui('Загрузить проверенный релиз и перезапустить клиент?'))!=W.QMessageBox.StandardButton.Yes:return
            release=r[0];secret=key[0]
            def work():
                dest=settings.ROOT/'updates';dest.mkdir(parents=True,exist_ok=True)
                with tempfile.TemporaryDirectory(dir=dest) as d:
                    archive=update.download_release(release,d,secret);return update.prepare_install(archive,dest,expected_version=release['version'])
            staged(work)
        def apply_local():
            if self.active:return msg.setText(_ui('Завершите активные задания перед перезапуском'))
            path=W.QFileDialog.getOpenFileName(w,_ui('Архив релиза'),'','ZIP (*.zip)')[0]
            if not path:return
            digest,ok=W.QInputDialog.getText(w,'SHA-256',_ui('Контрольная сумма из доверенного источника'))
            if not ok:return
            staged(lambda:update.prepare_install(path,settings.ROOT/'updates',digest=digest.strip()))
        find=button(row,_ui('Проверить'),check);install=button(row,_ui('Установить и перезапустить'),apply);install.setEnabled(False);local=button(l,_ui('Установить локальный ZIP…'),apply_local);button(row,_ui('Сохранить настройки'),save_config);w.show()
