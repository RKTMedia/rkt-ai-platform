"""Native Qt document and media previews. Local files only; no document code execution."""
from rkt_qt.language import text as _ui
from pathlib import Path
import shutil, os
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from .documents import preview_kind, document_text
from .dialog_ui import dialog as make_dialog, decorate_button, action_row


def reveal_parent(path):
    parent=Path(path).resolve().parent
    return G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(parent)))


def configure_seek(slider,player):
    slider.setAccessibleName(_ui('Позиция воспроизведения'))
    slider.setSingleStep(1000)
    slider.setPageStep(10000)
    slider.setRange(0,0)

    def sync(value):
        if not slider.isSliderDown():
            with C.QSignalBlocker(slider):
                slider.setValue(int(value))

    def duration(value):
        with C.QSignalBlocker(slider):
            slider.setRange(0,max(0,min(int(value),2147483647)))

    player.durationChanged.connect(duration)
    player.positionChanged.connect(sync)
    slider.valueChanged.connect(player.setPosition)


def show(parent,path,cleanup=False):
    p=Path(path).resolve();kind=preview_kind(p.suffix)
    dialog,layout=make_dialog(parent,_ui('Предпросмотр · ')+p.name,(980,740))
    if not cleanup:
        title=W.QLabel(str(p));title.setTextFormat(C.Qt.TextFormat.PlainText);title.setProperty('role','muted');title.setWordWrap(True)
        title.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse);layout.addWidget(title)
    close_functions=[]
    def finalize(*_):
        for fn in close_functions:
            try:fn()
            except Exception:pass
        if cleanup:shutil.rmtree(p.parent,ignore_errors=True)
    dialog.finished.connect(finalize)
    try:
        if kind in ('image','pdf'):
            view=W.QScrollArea();view.setWidgetResizable(True);label=W.QLabel();label.setAlignment(C.Qt.AlignmentFlag.AlignCenter);view.setWidget(label);bar=W.QHBoxLayout();layout.addLayout(bar);layout.addWidget(view,1)
            if kind=='image':
                reader=G.QImageReader(str(p));s=reader.size()
                if not s.isValid() or s.width()*s.height()>40_000_000:raise ValueError(_ui('Некорректное или слишком большое изображение'))
                reader.setAutoTransform(True);im=reader.read()
                if im.isNull():raise ValueError(reader.errorString())
                pix=G.QPixmap.fromImage(im);label.setPixmap(pix.scaled(1600,1300,C.Qt.AspectRatioMode.KeepAspectRatio,C.Qt.TransformationMode.SmoothTransformation))
                bar.addWidget(W.QLabel(f'{im.width()} × {im.height()}'));bar.addStretch(1)
            else:
                try:
                    import fitz
                except ImportError as exc:
                    raise RuntimeError('PDF preview is optional; install requirements-pdf.txt') from exc
                if p.stat().st_size>64*1024**2:raise ValueError(_ui('PDF слишком большой для предпросмотра'))
                doc=fitz.open(p);close_functions.append(doc.close)
                if not doc.page_count:raise ValueError(_ui('PDF не содержит страниц'))
                page=[0];prev=W.QPushButton(_ui('Назад'));nxt=W.QPushButton(_ui('Далее'));counter=W.QLabel();bar.addWidget(prev);bar.addWidget(counter);bar.addWidget(nxt);bar.addStretch(1)
                def draw(delta=0):
                    page[0]=min(max(0,page[0]+delta),doc.page_count-1);pg=doc[page[0]];scale=min(1.7,1400/max(1,pg.rect.width),1600/max(1,pg.rect.height));px=pg.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False);im=G.QImage(px.samples,px.width,px.height,px.stride,G.QImage.Format.Format_RGB888).copy();label.setPixmap(G.QPixmap.fromImage(im));counter.setText(f'{page[0]+1} / {doc.page_count}');prev.setEnabled(page[0]>0);nxt.setEnabled(page[0]+1<doc.page_count)
                prev.clicked.connect(lambda:draw(-1));nxt.clicked.connect(lambda:draw(1));draw()
        elif kind=='media':
            from PySide6.QtMultimedia import QMediaPlayer,QAudioOutput
            from PySide6.QtMultimediaWidgets import QVideoWidget
            player=QMediaPlayer(dialog);audio=QAudioOutput(dialog);video=QVideoWidget(dialog);player.setAudioOutput(audio);player.setVideoOutput(video);audio.setVolume(.6);layout.addWidget(video,1)
            video.setAspectRatioMode(C.Qt.AspectRatioMode.KeepAspectRatio)
            video.setAccessibleName(p.name)
            video.setVisible(p.suffix.lower() not in ('.wav','.mp3','.ogg','.flac','.m4a'))
            row=W.QHBoxLayout()
            layout.addLayout(row)
            play,pause,stop=[W.QPushButton(t) for t in (_ui('Воспроизвести'),_ui('Пауза'),_ui('Стоп'))]
            position=W.QSlider(C.Qt.Orientation.Horizontal)
            volume=W.QSlider(C.Qt.Orientation.Horizontal)
            configure_seek(position,player)
            volume.setAccessibleName(_ui('Громкость'))
            volume.setRange(0,100)
            volume.setValue(60)
            volume.setMaximumWidth(110)
            volume_label=W.QLabel(_ui('Громкость'))
            volume_label.setBuddy(volume)
            for w in (play,pause,stop,position,volume_label,volume):row.addWidget(w)
            state=W.QLabel()
            state.setTextFormat(C.Qt.TextFormat.PlainText)
            state.setWordWrap(True)
            layout.addWidget(state)
            play.clicked.connect(player.play)
            pause.clicked.connect(player.pause)
            stop.clicked.connect(player.stop)
            volume.valueChanged.connect(lambda n:audio.setVolume(n/100))
            player.errorOccurred.connect(lambda _,s:state.setText(s))
            player.setSource(C.QUrl.fromLocalFile(str(p)))
            close_functions.append(lambda:(player.stop(),player.setSource(C.QUrl())))
        else:
            view=W.QPlainTextEdit();view.setReadOnly(True);view.setPlainText(document_text(p));view.setFont(G.QFont('Consolas',10));layout.addWidget(view,1)
        buttons=action_row(layout);save=decorate_button(W.QPushButton(_ui('Сохранить копию')));close=decorate_button(W.QPushButton(_ui('Закрыть')))
        if not cleanup:
            folder=decorate_button(W.QPushButton(_ui('Открыть папку')));copy=decorate_button(W.QPushButton(_ui('Копировать путь')))
            folder.clicked.connect(lambda:reveal_parent(p));copy.clicked.connect(lambda:W.QApplication.clipboard().setText(str(p)))
            buttons.addWidget(folder);buttons.addWidget(copy)
        buttons.addWidget(save);buttons.addWidget(close)
        save.clicked.connect(lambda:save_copy(dialog,p));close.clicked.connect(dialog.close);dialog.show()
        if parent is not None:
            from shiboken6 import isValid
            previous=getattr(parent,'_current_file_preview',None)
            parent._current_file_preview=dialog
            if previous is not None and isValid(previous):previous.close()
        return dialog
    except BaseException:
        finalize();dialog.deleteLater();raise


def save_copy(dialog,p):
    from .artifacts import save_suggestion
    dest=W.QFileDialog.getSaveFileName(dialog,_ui('Сохранить'),save_suggestion(p.name))[0]
    if dest:
        try:shutil.copy2(p,dest)
        except OSError as e:W.QMessageBox.critical(dialog,_ui('Ошибка'),str(e))
