import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest
from rkt_client.qt_workspace import QtWorkspace
from rkt_client.live_feed import TimelineView
from rkt_client.store import Store


class HistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=W.QApplication.instance() or W.QApplication([])

    def test_archive_drains_160_events_without_new_notifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'project').mkdir()
            store=Store(root/'db'/'workspace.sqlite3')
            timer=C.QTimer()
            timer.setSingleShot(True)
            try:
                space=store.create_space('RKT',root/'project','RKT',['a'])
                cid=store.create_chat(space['id'],'chat','professional','workspace',32768,compute='a')['id']
                with store.db:
                    store.db.executemany('INSERT INTO events(chat,data) VALUES(?,?)',
                        [(cid,'{"kind":"answer","text":"row"}')]*320)
                w=Mock(cid=cid,store=store,_store_timer=timer,_closed=False,_list_dirty=False,
                       _store_dirty=False,_first_seq=161,remote_text='',rendered_events={},profiles={})
                w.ux.queued.return_value=[]
                w.reset_view.side_effect=lambda:setattr(w,'_first_seq',0)
                w.read_events.side_effect=lambda:QtWorkspace.read_events(w)
                timer.timeout.connect(lambda:QtWorkspace.flush_store(w))
                QtWorkspace.older_history(w)
                self.assertLessEqual(w.cursor,32)
                for _ in range(150):
                    if w.cursor==160:break
                    QTest.qWait(20)
                self.assertEqual(list(w.rendered_events),list(map(str,range(1,161))))
                self.assertEqual(w.message.call_count,160)
                self.assertFalse(timer.isActive())
                w.ux.update.assert_not_called()
            finally:
                timer.stop()
                store.close()

    def test_queued_tail_does_not_override_navigation(self):
        owner=Mock()
        owner.follow.get.return_value=True
        view=TimelineView(owner)
        try:
            bar=view.verticalScrollBar()
            bar.setRange(0,1000)
            bar.setValue(450)
            view.sync_tail()
            view.invalidate_tail()
            QTest.qWait(10)
            self.assertFalse(view.tail_pinned)
            self.assertNotEqual(bar.value(),1000)
        finally:
            view.close()
            view.deleteLater()

    def test_reduced_motion_wheel_moves_immediately(self):
        from PySide6.QtGui import QWheelEvent
        from rkt_qt.theme import SCROLL_MS
        view=TimelineView(Mock())
        previous=self.app.property('rktReduceMotion')
        try:
            self.app.setProperty('rktReduceMotion',True)
            bar=view.verticalScrollBar()
            bar.setRange(0,1000)
            bar.setValue(450)
            event=QWheelEvent(C.QPointF(15,15),C.QPointF(15,15),C.QPoint(),C.QPoint(0,120),
                              C.Qt.MouseButton.NoButton,C.Qt.KeyboardModifier.NoModifier,
                              C.Qt.ScrollPhase.ScrollUpdate,False)
            view.wheelEvent(event)
            self.assertLess(bar.value(),450)
            self.assertEqual(view.wheel_animation.duration(),SCROLL_MS)
            self.assertEqual(view.wheel_animation.state(),C.QAbstractAnimation.State.Stopped)
            self.assertTrue(view.accessibleName())
        finally:
            self.app.setProperty('rktReduceMotion',previous)
            view.close()
            view.deleteLater()
    def test_attachment_thumbnail_and_keyboard_actions(self):
        from PySide6.QtGui import QImage
        from rkt_client.live_feed import AttachmentPreview
        from rkt_client.qt_theme import palette
        from unittest.mock import patch
        from rkt_client.qt_preview import save_copy
        owner=Mock(pal=palette())
        owner.font_size.get.return_value=11
        owner.follow.get.return_value=False
        view=TimelineView(owner)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                source=Path(tmp)/'wide.png'
                dest=Path(tmp)/'copy.png'
                image=QImage(640,320,QImage.Format.Format_RGB32)
                image.fill(0xff336699)
                self.assertTrue(image.save(str(source)))
                opened=Mock()
                row=view.records.append(kind='file',title=source.name,text=source.name,path=source,
                    preview=True,open=opened,save=lambda:save_copy(view,source))
                view.previews.start(AttachmentPreview(source,row['id'],view.preview_ready))
                self.assertTrue(view.previews.waitForDone(4000))
                self.app.processEvents()
                self.assertEqual(row['thumbnail'].size(),C.QSize(320,160))
                view.setCurrentIndex(view.records.index(0))
                QTest.keyClick(view,C.Qt.Key.Key_Return)
                opened.assert_called_once()
                with patch.object(W.QFileDialog,'getSaveFileName',return_value=(str(dest),'')):
                    QTest.keyClick(view,C.Qt.Key.Key_S,C.Qt.KeyboardModifier.ControlModifier)
                self.assertEqual(source.read_bytes(),dest.read_bytes())
                view.records.clear()
                view.install_preview(row['id'],image)
                self.assertEqual(view.records.rowCount(),0)
        finally:
            view.close()
            view.deleteLater()

    def test_system_theme_does_not_override_explicit_choice(self):
        from rkt_client import qt_theme
        from rkt_qt import theme
        from unittest.mock import patch
        for scheme,expected in [(C.Qt.ColorScheme.Light,'Light'),(C.Qt.ColorScheme.Dark,'Dark')]:
            with patch.object(theme.G.QGuiApplication,'instance') as app:
                app.return_value.styleHints.return_value.colorScheme.return_value=scheme
                for factory in (theme.palette,qt_theme.palette):
                    self.assertEqual(factory('System','Violet'),factory(expected,'Violet'))
                    self.assertNotEqual(factory('Dark'),factory('Light'))

    def test_keyboard_seek_without_playback_feedback(self):
        from rkt_client.qt_preview import configure_seek
        class Playback(C.QObject):
            durationChanged=C.Signal(int)
            positionChanged=C.Signal(int)
        player=Playback()
        player.setPosition=Mock()
        slider=W.QSlider(C.Qt.Orientation.Horizontal)
        configure_seek(slider,player)
        player.durationChanged.emit(5000)
        player.positionChanged.emit(700)
        self.assertEqual(slider.value(),700)
        player.setPosition.assert_not_called()
        QTest.keyClick(slider,C.Qt.Key.Key_Right)
        player.setPosition.assert_called_once_with(1700)
        player.durationChanged.emit(0)
        self.assertEqual(player.setPosition.call_count,1)
        self.assertTrue(slider.accessibleName())
        slider.close()

    def test_notification_separates_redacted_details(self):
        from rkt_client.notifications import Inbox
        from rkt_client.qt_workspace import Value
        with tempfile.TemporaryDirectory() as root:
            store=Store(Path(root)/'test.sqlite3')
            try:
                owner=Mock(status=Value(''),inbox=Inbox(store),cid=None)
                for _ in range(2):
                    QtWorkspace.show_error(owner,'Traceback (fixture)\nBearer sample_value')
                self.assertNotIn('Traceback',owner.status.get())
                self.assertEqual(owner.inbox.count(),1)
                row=owner.inbox.list()[0]
                self.assertIn('Traceback',row['text'])
                self.assertNotIn('sample_value',row['text'])
                owner.inbox.read(row['id'])
                self.assertEqual(owner.inbox.count(),0)
                QtWorkspace.show_error(owner,'Нет подключения')
                self.assertIn('Нет подключения',owner.status.get())
            finally:store.close()

    def test_stop_overrides_approval_and_resets_observed_time(self):
        from unittest.mock import patch
        owner=Mock(cid='a',_phase=None,_phase_clock=None,_progress_row=None,
                   _history_end=None,_live=False,_stopping=set(),approval_counts={'a':1})
        chat={'mode':'assistant','status':'running'}
        with patch('rkt_client.qt_workspace.time.monotonic',side_effect=[2,67,70]):
            QtWorkspace.update_progress(owner,chat,True)
            QtWorkspace.update_progress(owner,chat,True)
            values=owner.scroll.records.change.call_args.kwargs
            self.assertEqual(values['title'],'Ожидает подтверждения')
            self.assertEqual(values['text'],'≥ 1:05')
            owner._stopping.add('a')
            QtWorkspace.update_progress(owner,chat,True)
            values=owner.scroll.records.change.call_args.kwargs
            self.assertEqual(values['title'],'Останавливаю задание')
            self.assertEqual(values['text'],'≥ 0:00')
        QtWorkspace.update_progress(owner,dict(chat,status='idle'),False)
        self.assertIsNone(owner._phase_clock)

    def test_title_resize_and_rebind(self):
        from rkt_client.qt_workspace import ChatTitle,Value
        source=Value('<test> ' + 'Название '*25)
        title=ChatTitle(source)
        try:
            title.resize(175,40)
            title.show()
            self.app.processEvents()
            self.assertTrue(title.text().endswith('…'))
            self.assertLessEqual(title.fontMetrics().horizontalAdvance(title.text()),175)
            self.assertEqual(title.accessibleName(),source.get())
            self.assertIn('&lt;test&gt;',title.toolTip())
            source.set('Короткий')
            self.assertEqual(title.text(),source.get())
            source.set('Название '*5)
            title.resize(1000,40)
            self.app.processEvents()
            self.assertEqual(title.text(),source.get().strip())
        finally:
            title.close()

    def test_artifact_selection_and_removal(self):
        from rkt_qt.models import table,fill,selected
        from types import SimpleNamespace
        view=table(['File'])
        box=W.QPushButton()
        hint=W.QLabel()
        ctx=SimpleNamespace(arttree=view,art_buttons=[box],art_hint=hint,selected_artifact=lambda:selected(view))
        def refresh(*args):
            QtWorkspace.refresh_art_actions(ctx)
        view.model().rowsRemoved.connect(refresh)
        view.model().rowsInserted.connect(refresh)
        view.selectionModel().currentChanged.connect(refresh)
        refresh()
        self.assertFalse(box.isEnabled())
        fill(view,[('1',['test.png'])])
        self.assertFalse(box.isEnabled())
        view.selectRow(0)
        self.assertTrue(box.isEnabled())
        fill(view,[])
        self.assertFalse(box.isEnabled())
        self.assertFalse(hint.isHidden())
        for widget in (view,box,hint):widget.close()

    def test_numeric_columns_keep_alignment_after_update(self):
        from rkt_qt.models import table,fill
        v=table(['File','Size'],numeric=(1,))
        role=C.Qt.ItemDataRole.TextAlignmentRole
        try:
            for size in ('1','12 456','—'):
                fill(v,[('id',['a.png',size])])
                for i,side in enumerate((C.Qt.AlignmentFlag.AlignLeft,C.Qt.AlignmentFlag.AlignRight)):
                    align=v.model().index(0,i).data(role)
                    self.assertTrue(align & side)
                    self.assertEqual(align,v.model().headerData(i,C.Qt.Orientation.Horizontal,role))
        finally:v.close()


class LocalExportTests(unittest.TestCase):
    def test_duplicates_and_other_chat(self):
        from unittest.mock import patch
        from rkt_client import artifacts
        with tempfile.TemporaryDirectory() as temp, patch.object(artifacts,'CLIENT_ROOT',Path(temp)):
            source=artifacts.artifact_path('space','one','tools','page.png')
            source.write_bytes(b'page')
            event={'path':str(source),'name':'page.png'}
            dest=artifacts.export_results(temp,'space','one',[event,event])
            self.assertEqual(sorted(p.name for p in dest.iterdir()),['001-page.png','002-page.png'])
            self.assertEqual((dest/'002-page.png').read_bytes(),b'page')
            with self.assertRaises(PermissionError):
                artifacts.export_results(temp,'space','two',[event])
            with self.assertRaises(ValueError):
                artifacts.export_results(temp,'space','one',[dict(event,name='../outside.png')])

class TransferTests(unittest.TestCase):
    def test_incomplete_or_invalid_download_preserves_destination(self):
        from io import BytesIO
        from rkt_client.api import download_path
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'result.png'
            target.write_bytes(b'old')
            for size in ('4','2','-1','unknown',''):
                response=BytesIO(b'new')
                response.headers={'Content-Length':size}
                api=Mock()
                api.request.return_value=response
                with self.assertRaises(IOError):
                    download_path(api,'route',target)
                self.assertEqual(target.read_bytes(),b'old')
                self.assertEqual(list(Path(d).iterdir()),[target])

    def test_bad_image_can_recover_and_reuse_thumbnail(self):
        from PySide6.QtGui import QImage
        from rkt_client.live_feed import AttachmentPreview, _thumbnail
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'result.png'
            path.write_bytes(b'bad')
            signal=Mock()
            job=AttachmentPreview(path,42,signal)
            job.run()
            self.assertTrue(signal.emit.call_args.args[1].isNull())
            img=QImage(50,60,QImage.Format.Format_RGB32)
            img.fill(0)
            self.assertTrue(img.save(str(path)))
            job.run()
            self.assertFalse(signal.emit.call_args.args[1].isNull())
            hits=_thumbnail.cache_info().hits
            job.run()
            self.assertEqual(_thumbnail.cache_info().hits,hits+1)


class ErrorTextTests(unittest.TestCase):
    def test_ui_does_not_render_markup_or_credentials(self):
        from rkt_client.api import user_error, ApiError
        for e in ('<img src="local">','Traceback: internal','token=fixture','Bearer fixture',ApiError(503,'internal')):
            self.assertNotIn('fixture',user_error(e))
            self.assertNotIn('<',user_error(e))
            self.assertNotIn('internal',user_error(e))
        self.assertIn('подключение',user_error(TimeoutError()))
        self.assertEqual(user_error('Укажите название'),'Укажите название')
